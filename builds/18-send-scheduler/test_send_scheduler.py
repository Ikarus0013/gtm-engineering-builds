import unittest
from datetime import date, datetime, timezone

from send_scheduler import Config, Mailbox, Send, capacity_report, parse_start, schedule

UTC = timezone.utc
MONDAY = datetime(2026, 3, 2, 7, 0, tzinfo=UTC)


def sends(n, tz="Europe/London", domain="{i}.example", **kw):
    return [Send(f"s{i}", f"p{i}@{domain.format(i=i)}", tz, **kw) for i in range(n)]


class SchedulerTest(unittest.TestCase):
    def test_slots_fall_inside_recipient_business_hours(self):
        queue = sends(4, "America/Los_Angeles") + sends(4, "Asia/Singapore", domain="sg{i}.example")
        plan = schedule(queue, [Mailbox("a@x.example")], MONDAY)
        self.assertEqual(len(plan.slots), 8)
        for s in plan.slots:
            self.assertTrue(9 <= s["local"].hour < 17, s)
            self.assertLess(s["local"].weekday(), 5)

    def test_daily_cap_and_carry_over_with_reason(self):
        plan = schedule(sends(7), [Mailbox("a@x.example", daily_cap=3)], MONDAY, Config(horizon_days=2))
        self.assertEqual(len(plan.slots), 6)
        self.assertEqual(plan.usage[("a@x.example", date(2026, 3, 2))], 3)
        self.assertEqual(plan.carry, [{"id": "s6", "to": "p6@6.example", "reason": "mailbox capacity"}])

    def test_warmup_ramp_limits_new_mailbox(self):
        mb = Mailbox("new@x.example", daily_cap=40, warmup_started=date(2026, 3, 2), ramp_start=2, ramp_step=3)
        self.assertEqual([mb.cap_on(date(2026, 3, d)) for d in (1, 2, 3, 20)], [0, 2, 5, 40])
        plan = schedule(sends(10), [mb], MONDAY, Config(horizon_days=2))
        self.assertEqual(plan.usage[("new@x.example", date(2026, 3, 2))], 2)
        self.assertEqual(plan.usage[("new@x.example", date(2026, 3, 3))], 5)

    def test_min_gap_between_sends_from_one_mailbox(self):
        cfg = Config(min_gap_s=300, jitter_s=60)
        plan = schedule(sends(6, "America/New_York") + sends(6, domain="uk{i}.example"),
                        [Mailbox("a@x.example")], MONDAY, cfg)
        times = [s["at"] for s in plan.slots]
        gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
        self.assertGreaterEqual(min(gaps), 300)

    def test_recipient_domain_throttle_spreads_over_days(self):
        queue = sends(5, domain="bigco.example")
        plan = schedule(queue, [Mailbox("a@x.example")], MONDAY, Config(per_domain_daily=2, horizon_days=2))
        per_day = sorted(s["local"].day for s in plan.slots)
        self.assertEqual(per_day, [2, 2, 3, 3])
        self.assertEqual(plan.carry[0]["reason"], "recipient domain throttle")

    def test_priority_gets_the_scarce_slot(self):
        queue = sends(3) + [Send("vip", "ceo@vip.example", "Europe/London", priority=9)]
        plan = schedule(queue, [Mailbox("a@x.example", daily_cap=1)], MONDAY, Config(horizon_days=1))
        self.assertEqual([s["id"] for s in plan.slots], ["vip"])

    def test_load_is_spread_evenly_across_mailboxes(self):
        boxes = [Mailbox("a@x.example", daily_cap=20), Mailbox("b@x.example", daily_cap=20)]
        plan = schedule(sends(10), boxes, MONDAY)
        self.assertEqual(plan.usage[("a@x.example", date(2026, 3, 2))], 5)
        self.assertEqual(plan.usage[("b@x.example", date(2026, 3, 2))], 5)

    def test_sticky_mailbox_is_honoured_or_carried(self):
        boxes = [Mailbox("a@x.example"), Mailbox("b@x.example")]
        queue = [Send("f1", "p@one.example", "UTC", mailbox="b@x.example"),
                 Send("f2", "p@two.example", "UTC", mailbox="gone@x.example")]
        plan = schedule(queue, boxes, MONDAY)
        self.assertEqual(plan.slots[0]["mailbox"], "b@x.example")
        self.assertEqual(plan.carry[0]["reason"], "unknown mailbox")

    def test_bad_timezone_carries_one_send_not_the_whole_plan(self):
        queue = [Send("bad", "p@one.example", "Mars/Phobos"), Send("ok", "p@two.example", "UTC")]
        plan = schedule(queue, [Mailbox("a@x.example")], MONDAY)
        self.assertEqual([s["id"] for s in plan.slots], ["ok"])
        self.assertEqual(plan.carry, [{"id": "bad", "to": "p@one.example", "reason": "unknown timezone 'Mars/Phobos'"}])

    def test_start_with_an_offset_is_converted_to_utc(self):
        self.assertEqual(parse_start("2026-03-02T09:00:00+02:00"), MONDAY)
        self.assertEqual(parse_start("2026-03-02T07:00:00"), MONDAY)
        self.assertEqual(parse_start("2026-03-02T07:00:00Z"), MONDAY)

    def test_weekends_and_holidays_are_skipped(self):
        friday_evening = datetime(2026, 3, 6, 18, 0, tzinfo=UTC)
        cfg = Config(holidays=frozenset({date(2026, 3, 9)}))
        plan = schedule(sends(1), [Mailbox("a@x.example")], friday_evening, cfg)
        self.assertEqual(plan.slots[0]["local"].date(), date(2026, 3, 10))

    def test_same_seed_same_plan(self):
        a = schedule(sends(12), [Mailbox("a@x.example"), Mailbox("b@x.example")], MONDAY)
        b = schedule(sends(12), [Mailbox("a@x.example"), Mailbox("b@x.example")], MONDAY)
        self.assertEqual(a.slots, b.slots)
        c = schedule(sends(12), [Mailbox("a@x.example"), Mailbox("b@x.example")], MONDAY, Config(seed=8))
        self.assertNotEqual(a.slots, c.slots)

    def test_capacity_report_counts(self):
        boxes = [Mailbox("a@x.example", daily_cap=2)]
        rep = capacity_report(schedule(sends(3), boxes, MONDAY, Config(horizon_days=1)), boxes)
        self.assertEqual((rep["scheduled"], rep["carried_over"]), (2, 1))
        self.assertEqual(rep["by_day"][0], {"day": "2026-03-02", "mailbox": "a@x.example", "used": 2, "cap": 2})


if __name__ == "__main__":
    unittest.main()
