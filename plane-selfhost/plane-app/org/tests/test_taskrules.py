"""Unit tests for the task rules that need no database (taskrules.py)."""

import unittest
from datetime import date, datetime

from taskrules import (OPEN_STATUSES, STATUSES, add_working_days, chain_order, clean_fields, escalation_step, intake_values,
                       recurrence_period, render_title, status_key, working_days_between)


class Statuses(unittest.TestCase):
    def test_six_statuses_with_blocked_as_a_second_started_state(self):
        self.assertEqual(list(STATUSES), ["backlog", "todo", "in_progress", "blocked", "done", "cancelled"])
        self.assertEqual(STATUSES["blocked"], ("Blocked", "started"))
        self.assertEqual(OPEN_STATUSES, ("backlog", "todo", "in_progress", "blocked"))

    def test_status_comes_from_the_group_and_blocked_from_the_name(self):
        self.assertEqual(status_key("In Progress", "started"), "in_progress")
        self.assertEqual(status_key("blocked ", "started"), "blocked")
        self.assertEqual(status_key("Whatever", "unstarted"), "todo")
        self.assertEqual(status_key("Triage", "triage"), "backlog")
        self.assertEqual(status_key("Shipped", "completed"), "done")
        self.assertEqual(status_key("Won't do", "cancelled"), "cancelled")


class WorkingDays(unittest.TestCase):
    def test_weekends_are_skipped(self):
        thursday = date(2026, 12, 3)
        self.assertEqual(add_working_days(thursday, 0), thursday)
        self.assertEqual(add_working_days(thursday, 1), date(2026, 12, 4))
        self.assertEqual(add_working_days(thursday, 2), date(2026, 12, 7))      # over the weekend
        self.assertEqual(add_working_days(thursday, 10), date(2026, 12, 17))

    def test_a_start_on_the_weekend_counts_from_monday(self):
        self.assertEqual(add_working_days(date(2026, 12, 5), 0), date(2026, 12, 7))
        self.assertEqual(add_working_days(date(2026, 12, 6), 1), date(2026, 12, 8))


class Intake(unittest.TestCase):
    FIELDS = [{"key": "reference", "label": "Claim reference", "required": True}, {"key": "customer", "label": "Customer"}]

    def test_fields_are_checked(self):
        self.assertEqual(clean_fields(self.FIELDS)[1], {"key": "customer", "label": "Customer", "required": False})
        for bad in ([{"key": "1x", "label": "X"}], [{"key": "a", "label": ""}], [{"key": "a", "label": "A"}, {"key": "a", "label": "B"}], "x"):
            with self.assertRaises(ValueError):
                clean_fields(bad)

    def test_values_follow_the_template(self):
        fields = clean_fields(self.FIELDS)
        self.assertEqual(intake_values(fields, {"reference": " C-1 ", "other": "ignored"}), {"reference": "C-1", "customer": ""})
        with self.assertRaisesRegex(ValueError, "Claim reference is required"):
            intake_values(fields, {"customer": "Ann"})

    def test_title_pattern(self):
        self.assertEqual(render_title("Claim {reference}: {customer}", {"reference": "C-1", "customer": "Ann Lee"}), "Claim C-1: Ann Lee")
        self.assertEqual(render_title("Claim {reference}: {customer}", {"reference": "C-1", "customer": ""}), "Claim C-1")
        self.assertEqual(render_title("Case {unknown}", {}), "Case {unknown}")


class Chain(unittest.TestCase):
    def test_tasks_of_a_parent_come_in_chain_order(self):
        t = lambda i, prev, hour: {"id": i, "previous_issue_id": prev, "created_at": datetime(2026, 12, 3, hour)}
        tasks = [t("survey", "register", 11), t("loose", None, 10), t("register", None, 9), t("bids", "survey", 12)]
        self.assertEqual([x["id"] for x in chain_order(tasks)], ["register", "survey", "bids", "loose"])


class Escalation(unittest.TestCase):
    def test_working_days_overdue_skip_the_weekend(self):
        friday = date(2026, 12, 4)
        self.assertEqual(working_days_between(friday, friday), 0)
        self.assertEqual(working_days_between(friday, date(2026, 12, 6)), 0)       # Sunday: still no working day late
        self.assertEqual(working_days_between(friday, date(2026, 12, 7)), 1)       # Monday
        self.assertEqual(working_days_between(friday, date(2026, 12, 11)), 5)
        self.assertEqual(working_days_between(friday, date(2026, 12, 1)), 0)       # not overdue at all

    def test_lead_first_then_the_role_above_after_the_same_again(self):
        self.assertEqual([escalation_step(n, 2) for n in range(6)], [0, 0, 1, 1, 2, 2])
        self.assertEqual(escalation_step(1, 1), 1)
        self.assertEqual(escalation_step(2, 1), 2)

    def test_zero_days_switches_escalation_off(self):
        self.assertEqual(escalation_step(40, 0), 0)


class Recurring(unittest.TestCase):
    def test_one_ticket_per_iso_week_or_month(self):
        self.assertEqual(recurrence_period("weekly", date(2026, 12, 3)), ("2026-W49", "week 49, 2026"))
        self.assertEqual(recurrence_period("weekly", date(2027, 1, 1)), ("2026-W53", "week 53, 2026"))   # the ISO year of that week
        self.assertEqual(recurrence_period("monthly", date(2026, 12, 3)), ("2026-12", "December 2026"))
        self.assertEqual(recurrence_period("none", date(2026, 12, 3)), (None, None))


if __name__ == "__main__":
    unittest.main()
