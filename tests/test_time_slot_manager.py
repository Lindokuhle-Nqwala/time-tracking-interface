"""Unit tests for the arranging rules.  Run:  python -m unittest discover tests"""

import unittest

from lib.time_slot_manager import NoCapacityError, arrange, free_gaps, free_minutes

DAY = (7 * 60, 18 * 60, 12 * 60, 13 * 60)  # 07:00-18:00, lunch 12:00-13:00


def clock(blocks):
    return [f'{s // 60:02d}:{s % 60:02d}-{e // 60:02d}:{e % 60:02d}' for s, e in blocks]


class ArrangeTests(unittest.TestCase):
    def test_first_entry_starts_at_start_of_day(self):
        self.assertEqual(clock(arrange(120, [], *DAY)), ['07:00-09:00'])

    def test_five_two_hour_entries_line_up_around_lunch(self):
        busy, placed = [], []
        for _ in range(5):
            blocks = arrange(120, busy, *DAY)
            placed.append(clock(blocks))
            busy += blocks
        self.assertEqual(placed, [
            ['07:00-09:00'],
            ['09:00-11:00'],
            ['11:00-12:00', '13:00-14:00'],
            ['14:00-16:00'],
            ['16:00-18:00'],
        ])
        self.assertEqual(free_minutes(busy, *DAY), 0)

    def test_sixth_entry_is_refused_when_day_is_full(self):
        busy = [(7 * 60, 12 * 60), (13 * 60, 18 * 60)]
        with self.assertRaises(NoCapacityError) as raised:
            arrange(30, busy, *DAY)
        self.assertEqual(raised.exception.available, 0)

    def test_entry_longer_than_the_working_day_is_refused(self):
        with self.assertRaises(NoCapacityError) as raised:
            arrange(11 * 60, [], *DAY)
        self.assertEqual(raised.exception.available, 10 * 60)

    def test_whole_day_fits_exactly(self):
        self.assertEqual(clock(arrange(10 * 60, [], *DAY)),
                         ['07:00-12:00', '13:00-18:00'])

    def test_never_overlaps_time_already_logged(self):
        busy = [(8 * 60, 9 * 60 + 30)]  # 08:00-09:30 already logged
        self.assertEqual(clock(arrange(120, busy, *DAY)),
                         ['07:00-08:00', '09:30-10:30'])

    def test_fills_a_gap_left_between_existing_entries(self):
        busy = [(7 * 60, 9 * 60), (10 * 60, 12 * 60)]
        self.assertEqual(clock(arrange(60, busy, *DAY)), ['09:00-10:00'])

    def test_overlapping_existing_entries_are_handled(self):
        busy = [(7 * 60, 9 * 60), (8 * 60, 10 * 60), (9 * 60 + 30, 10 * 60 + 15)]
        self.assertEqual(clock(arrange(45, busy, *DAY)), ['10:15-11:00'])

    def test_time_logged_outside_working_hours_is_ignored(self):
        busy = [(5 * 60, 6 * 60), (19 * 60, 20 * 60)]
        self.assertEqual(clock(arrange(60, busy, *DAY)), ['07:00-08:00'])

    def test_entry_running_into_working_hours_pushes_the_start(self):
        busy = [(6 * 60, 7 * 60 + 30)]
        self.assertEqual(clock(arrange(60, busy, *DAY)), ['07:30-08:30'])

    def test_minutes_are_supported(self):
        self.assertEqual(clock(arrange(150, [], *DAY)), ['07:00-09:30'])

    def test_zero_or_negative_duration_is_rejected(self):
        for bad in (0, -30):
            with self.assertRaises(ValueError):
                arrange(bad, [], *DAY)

    def test_free_gaps_exclude_lunch(self):
        self.assertEqual(clock(free_gaps([], *DAY)), ['07:00-12:00', '13:00-18:00'])

    def test_day_without_lunch_break(self):
        day = (7 * 60, 18 * 60, 12 * 60, 12 * 60)
        self.assertEqual(clock(arrange(11 * 60, [], *day)), ['07:00-18:00'])


if __name__ == '__main__':
    unittest.main()
