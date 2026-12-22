from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

import assignments as a


class ScopedReviewerTest(TestCase):
    def test_scoped_reviewer_can_see_and_review_only_the_assigned_card(self):
        viewer = a.Viewer("reviewer", "Unit", False, False, assigned_reviewer=True)
        task = a.Assignment("task", "Task", "executor", "", "Unit", "", "", "", a.ACTIVE, "", "",
                            reviewer="reviewer", published=True)
        self.assertTrue(viewer.can_view(task))
        self.assertTrue(viewer.can_review(task))
        self.assertFalse(viewer.can_publish(task))
        self.assertFalse(viewer.can_view(replace(task, reviewer="other")))
        self.assertFalse(viewer.can_view(replace(task, reviewer="")))
        self.assertFalse(viewer.can_review(replace(task, employee_id="reviewer")))

    def test_scoped_reviewer_requires_explicit_employee_link(self):
        staff = {"p": {"ФИО": "Name", a.MAX_ID: "23"}}
        with patch.object(a, "is_assigned_reviewer", return_value=True), patch.object(a, "manager_roles", return_value=(False, False)):
            self.assertEqual(a.resolve_reviewer({a.REVIEWER_LINK: ["p"]}, staff, {"23": ["p"]}, set()), ("p", False))
            self.assertEqual(a.resolve_reviewer({a.REVIEWER: "23"}, staff, {"23": ["p"]}, set()), ("", True))
            self.assertEqual(a.resolve_reviewer({a.REVIEWER_LINK: ["p"]}, staff, {"23": ["p"]}, {"p"}), ("", True))
