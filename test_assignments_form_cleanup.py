import hashlib
import unittest
from copy import deepcopy
from unittest import mock

import assignments as a
import ditable
from scripts import assignments_form_cleanup as cleanup


FIRST = "Согласовать календарь испытаний"
SECOND = "Подготовить перечень материалов"


class AssignmentFormCleanupTest(unittest.TestCase):
    def setUp(self):
        self.client = mock.Mock(spec=ditable.Ditable)
        self.metadata = {"metadata": {"tables": [
            {"name": a.TASKS, "_id": "tasks", "columns": [
                {"name": cleanup.TITLE, "key": "0000", "type": "text"},
                {"name": cleanup.PARTICIPANTS_LINK, "key": "0001", "type": "link", "data": {
                    "table_id": "tasks", "other_table_id": "participants", "link_id": "1001",
                    "is_multiple": True,
                }},
                {"name": a.PUBLICATION, "key": "0002", "type": "single-select", "data": {
                    "options": [{"id": "1", "name": a.PUBLISHED}],
                }},
            ]},
            {"name": a.PARTICIPANTS, "_id": "participants", "columns": [
                {"name": cleanup.DESIGNATION, "key": "0000", "type": "text"},
                {"name": cleanup.TITLE, "key": "0001", "type": "link", "data": {
                    "table_id": "participants", "other_table_id": "tasks", "link_id": "1001",
                    "is_multiple": False,
                }},
            ]},
        ]}}
        self.tasks = {
            "first": {"_id": "first", cleanup.PARTICIPANTS_LINK: [{"row_id": "person-1", "display_value": FIRST}],
                      a.REPORT_MODE: a.SHARED, "Срок исполнения": "2026-09-10", a.PUBLICATION: ""},
            "second": {"_id": "second", "0000": "  ", "0001": ["person-2"], "0002": None},
        }
        self.participants = {
            "person-1": {"_id": "person-1", cleanup.TITLE: ["first"], cleanup.DESIGNATION: FIRST},
            "person-2": {"_id": "person-2", "0001": [{"row_id": "second"}], "0000": SECOND},
        }
        self.client.base_request.return_value = self.metadata
        self.client.list_rows.side_effect = lambda _: deepcopy(list(self.tasks.values()))
        self.client._read_row.side_effect = self.read_row
        self.client.update_rows.side_effect = self.write_rows

    def read_row(self, table, row_id):
        rows = self.tasks if table == a.TASKS else self.participants
        return deepcopy(rows[row_id])

    def write_rows(self, table, updates):
        self.assertEqual(table, a.TASKS)
        for update in updates:
            self.tasks[update["row_id"]].update(update["row"])

    def recover(self, *, apply=False):
        return cleanup.recover_titles(self.client, allowed_titles={FIRST, SECOND}, apply=apply)

    def test_preview_then_restores_only_titles_and_is_idempotent(self):
        original_tasks = deepcopy(self.tasks)
        original_participants = deepcopy(self.participants)
        expected = [cleanup.TitleRecovery("first", "person-1", FIRST),
                    cleanup.TitleRecovery("second", "person-2", SECOND)]
        self.assertEqual(self.recover(), expected)
        self.client.update_rows.assert_not_called()
        self.assertEqual(self.recover(apply=True), expected)
        self.assertEqual(self.tasks, {
            "first": {**original_tasks["first"], cleanup.TITLE: FIRST},
            "second": {**original_tasks["second"], cleanup.TITLE: SECOND},
        })
        self.assertEqual(self.participants, original_participants)
        self.assertEqual(self.client.update_rows.call_args_list, [
            mock.call(a.TASKS, [{"row_id": "first", "row": {cleanup.TITLE: FIRST}}]),
            mock.call(a.TASKS, [{"row_id": "second", "row": {cleanup.TITLE: SECOND}}]),
        ])
        self.assertEqual(self.recover(apply=True), [])
        self.assertEqual(self.client.update_rows.call_count, 2)

    def test_invalid_or_ambiguous_evidence_is_skipped(self):
        self.tasks.pop("second")
        original = deepcopy(self.tasks["first"])
        cases = (
            ({cleanup.TITLE: 123}, {}),
            ({cleanup.TITLE: "Заголовок уже заполнен"}, {}),
            ({cleanup.PARTICIPANTS_LINK: ["person-1", "person-2"]}, {}),
            ({}, {cleanup.TITLE: ["other-task"]}),
            ({}, {cleanup.TITLE: ["first", "other-task"]}),
            ({}, {cleanup.DESIGNATION: f"ФИО — {FIRST}"}),
            ({a.PUBLICATION: a.PUBLISHED}, {}),
        )
        for task_fields, participant_fields in cases:
            with self.subTest(task=task_fields, participant=participant_fields):
                self.tasks["first"] = {**original, **task_fields}
                self.participants["person-1"] = {"_id": "person-1", cleanup.TITLE: ["first"],
                                                 cleanup.DESIGNATION: FIRST, **participant_fields}
                self.assertEqual(self.recover(apply=True), [])
        self.client.update_rows.assert_not_called()

    def test_duplicate_known_titles_are_ambiguous(self):
        self.participants["person-2"]["0000"] = FIRST
        self.assertEqual(self.recover(apply=True), [])
        self.tasks["second"]["0000"] = FIRST
        self.assertEqual(self.recover(apply=True), [])
        self.client.update_rows.assert_not_called()

    def test_wrong_reverse_schema_fails_before_reading_rows(self):
        self.metadata["metadata"]["tables"][0]["columns"][1]["data"]["link_id"] = "different"
        with self.assertRaises(ValueError):
            self.recover(apply=True)
        self.client.list_rows.assert_not_called()
        self.client.update_rows.assert_not_called()

    def test_rechecks_changed_task_before_write(self):
        self.tasks.pop("first")
        for change in ({"0000": "Новый заголовок"}, {"0001": ["new-person"]}, {"0002": "1"}):
            with self.subTest(change=change):
                def concurrent_read(table, row_id):
                    row = self.read_row(table, row_id)
                    return {**row, **change} if table == a.TASKS else row

                self.client._read_row.side_effect = concurrent_read
                self.assertEqual(self.recover(apply=True), [])
        self.client.update_rows.assert_not_called()

    def test_rechecks_changed_source_before_write(self):
        self.tasks.pop("second")
        participant = self.participants["person-1"]
        self.client._read_row.side_effect = [participant, {**participant, cleanup.DESIGNATION: SECOND}]
        self.assertEqual(self.recover(apply=True), [])
        self.client.update_rows.assert_not_called()

    def test_unconfirmed_write_stops_without_retrying_or_changing_next_task(self):
        self.client.update_rows.side_effect = TimeoutError
        with self.assertRaises(cleanup.TitleRecoveryUncertain) as error:
            self.recover(apply=True)
        self.assertEqual(error.exception.recovery.task_id, "first")
        self.client.update_rows.assert_called_once()

    def test_lost_response_can_be_confirmed_by_readback(self):
        self.tasks.pop("second")

        def lost_response(table, updates):
            self.write_rows(table, updates)
            raise TimeoutError

        self.client.update_rows.side_effect = lost_response
        self.assertEqual(self.recover(apply=True), [
            cleanup.TitleRecovery("first", "person-1", FIRST),
        ])
        self.client.update_rows.assert_called_once()

    def test_allowed_titles_must_limit_the_operation_before_network_reads(self):
        for titles in ([], [FIRST, SECOND, "Третья тестовая задача"]):
            with self.subTest(titles=titles), self.assertRaises(ValueError):
                cleanup.recover_titles(self.client, allowed_titles=titles, apply=True)
        self.client.base_request.assert_not_called()
        self.assertEqual(cleanup.recover_titles(self.client, allowed_titles=[SECOND]), [
            cleanup.TitleRecovery("second", "person-2", SECOND),
        ])

    def test_allowed_fingerprints_match_exact_trimmed_title(self):
        self.participants["person-1"][cleanup.DESIGNATION] = f" {FIRST} "
        fingerprint = hashlib.sha256(FIRST.encode("utf-8")).hexdigest()
        self.assertEqual(cleanup.recover_titles(self.client, allowed_fingerprints=[fingerprint.upper()]), [
            cleanup.TitleRecovery("first", "person-1", FIRST),
        ])
        with self.assertRaises(ValueError):
            cleanup.recover_titles(self.client, allowed_fingerprints=["malformed"])
