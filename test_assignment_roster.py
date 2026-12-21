from __future__ import annotations

import os
import unittest
from unittest.mock import Mock, patch

import assignment_reports as reports
import assignment_roster as roster
import assignments as a


def link(*ids):
    return [{"row_id": row_id} for row_id in ids]


class DirectRosterTest(unittest.TestCase):
    def setUp(self):
        settings = patch.dict(os.environ, {"SGSN_ASSIGNMENTS_GROUPS_ENABLED": "1",
                                           "SGSN_ASSIGNMENTS_REPORTER_TARGET": "employee",
                                           "SGSN_ASSIGNMENTS_MANAGER_IDS": "30",
                                           "SGSN_ASSIGNMENTS_SERVICE_MANAGER_IDS": ""})
        settings.start()
        self.addCleanup(settings.stop)
        self.task = {"_id": "t1", "Поручение": "Проверка", "Срок исполнения": "2027-01-22",
                     "Состояние": a.ACTIVE}
        self.rows = {
            a.EMPLOYEES: [
                {"_id": row, "ФИО": row, a.MAX_ID: uid, "Управление": link("u")}
                for row, uid in (("e1", "10"), ("e2", "20"), ("manager", "30"))
            ],
            a.UNITS: [{"_id": "u", "Название": "Первое"}],
            a.TASKS: [self.task],
            a.PARTICIPANTS: [],
            a.REPORTS: [],
        }
        self.client = Mock()
        self.client.list_rows.side_effect = self.rows.__getitem__
        self.client._read_row.side_effect = lambda name, row_id: next(
            row.copy() for row in self.rows[name] if row["_id"] == row_id)
        self.client.update_rows.side_effect = self.update
        self.client.append_linked_row.side_effect = self.append
        self.client.add_staff_links_if_empty.side_effect = self.backfill
        self.client.base_request.return_value = {"metadata": {"tables": [
            {"name": name, "columns": [{"name": column, "key": column, "type": "text"} for column in columns]}
            for name, columns in (
                (a.TASKS, (*a.DIRECT_ROLES, a.DIRECT_SYNC, "Поручение", "Состояние", a.PUBLICATION, a.REPORT_MODE)),
                (a.PARTICIPANTS, (a.EXCLUDED,)),
            )
        ]}}

    def update(self, table, updates):
        for change in updates:
            row = next(row for row in self.rows[table] if row["_id"] == change["row_id"])
            row.update(change["row"])

    def append(self, table, values, field, target, row_id, *, additional_links):
        new = dict(values, _id=f"p{len(self.rows[table])+1}")
        new[field] = link(row_id)
        new.update({name: link(target_id) for name, _, target_id in additional_links})
        self.rows[table].append(new)
        return new["_id"]

    def backfill(self, table, row_id, field, target, target_rows):
        self.task[field] = link(*target_rows)

    def test_select_names_directly_and_materialize_each_participant_once(self):
        self.task.update({"Исполнители": link("e1", "e2"), a.PUBLICATION: a.PUBLISHED, "Состояние": ""})
        self.assertEqual(roster.synchronize(self.client), (1, 0))
        self.assertEqual(len(self.rows[a.PARTICIPANTS]), 2)
        self.assertNotEqual(a.one_link(self.rows[a.PARTICIPANTS][0]["Сотрудник"]),
                            a.one_link(self.rows[a.PARTICIPANTS][1]["Сотрудник"]))
        self.assertEqual(self.task[a.REPORT_MODE], a.INDIVIDUAL)
        self.assertEqual(self.task["Состояние"], a.ACTIVE)
        self.assertEqual(roster.synchronize(self.client), (0, 0))
        for uid in ("10", "20"):
            _, tasks = a.load(self.client, uid)
            self.assertEqual([task.id for task in tasks], ["t1"])
            self.assertFalse(a.publication_error(tasks[0]))

    def test_existing_unfilled_participant_does_not_block_the_new_roster(self):
        self.rows[a.PARTICIPANTS].append({"_id": "p1", "Поручение": link("t1"), "Назначение": "Черновик"})
        self.task["Исполнители"] = link("e1")
        self.assertEqual(roster.synchronize(self.client), (1, 0))
        old, selected = self.rows[a.PARTICIPANTS]
        self.assertEqual(old[a.EXCLUDED], a.YES)
        self.assertEqual(a.one_link(selected["Сотрудник"]), "e1")
        self.assertFalse(a.publication_error(a.load(self.client, "10")[1][0]))

    def test_removal_revokes_access_immediately_and_preserves_existing_reports(self):
        self.task["Исполнители"] = link("e1", "e2")
        roster.synchronize(self.client)
        record = self.rows[a.PARTICIPANTS][0]
        self.rows[a.REPORTS].append({
            "_id": "r1", "Поручение": link("t1"), "Участник": link(record["_id"]),
            "Что сдаётся": reports.PERSONAL, "Вид": a.FINAL, "Проверка": a.ACCEPTED,
        })
        self.task["Исполнители"] = link("e2")
        self.assertEqual(a.load(self.client, "10")[1], [])
        roster.synchronize(self.client)
        self.assertEqual(record[a.EXCLUDED], a.YES)
        self.assertEqual(len(self.rows[a.PARTICIPANTS]), 2)
        self.assertIn("r1", reports.overview(self.client, "30").reports)
        self.task["Исполнители"] = []
        roster.synchronize(self.client)
        self.assertEqual(a.load(self.client, "20")[1], [])
        self.assertEqual(len(self.rows[a.REPORTS]), 1)
        self.task["Исполнители"] = link("e1")
        roster.synchronize(self.client)
        self.assertEqual(len(self.rows[a.PARTICIPANTS]), 2)
        self.assertEqual(record[a.EXCLUDED], "")

    def test_partial_backfill_keeps_original_access_and_reuses_history(self):
        self.rows[a.PARTICIPANTS] = [
            {"_id": "p1", "Поручение": link("t1"), "Сотрудник": link("e1"), "Роль": "Исполнитель"},
            {"_id": "p2", "Поручение": link("t1"), "Сотрудник": link("e2"), "Роль": a.COEXECUTOR},
        ]
        self.task[a.REPORT_MODE] = a.INDIVIDUAL
        def fail_second(table, row_id, field, target, target_rows):
            if field == "Соисполнители":
                raise ValueError("partial migration")
            self.backfill(table, row_id, field, target, target_rows)
        self.client.add_staff_links_if_empty.side_effect = fail_second
        self.assertEqual(roster.synchronize(self.client), (0, 1))
        self.assertEqual(self.task[a.DIRECT_SYNC], a.DIRECT_MIGRATING)
        self.assertEqual(len(a.load(self.client, "20")[1]), 1)
        self.client.add_staff_links_if_empty.side_effect = self.backfill
        self.assertEqual(roster.synchronize(self.client), (1, 0))
        self.assertEqual(self.task[a.DIRECT_SYNC], a.YES)
        self.assertEqual(len(self.rows[a.PARTICIPANTS]), 2)

    def test_conflicting_card_assigns_nobody_and_never_touches_existing_row(self):
        self.task["Исполнители"] = link("e1")
        self.task["Соисполнители"] = link("e1")
        self.assertEqual(roster.synchronize(self.client), (0, 1))
        self.assertEqual(a.load(self.client, "10")[1], [])
        self.client.update_rows.assert_not_called()
        self.client.append_linked_row.assert_not_called()
