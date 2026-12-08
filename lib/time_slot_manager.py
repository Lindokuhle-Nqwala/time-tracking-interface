"""Places a duration into the free time of a working day.

All times here are minutes after midnight on one calendar day, so the logic
has no dependency on time zones, Jira or the database.

Rules:
  - time is only placed inside working hours
  - the lunch break is never used
  - time already logged that day is never overlapped
  - a new entry starts in the earliest free time and, if it meets lunch or an
    existing entry, continues in the next free time (so one entry can become
    more than one block)

Example with the default day (07:00-18:00, lunch 12:00-13:00): five 2-hour
entries become 07-09, 09-11, 11-12 + 13-14, 14-16 and 16-18.
"""


class NoCapacityError(ValueError):
    """The day does not have enough free working time for the entry."""

    def __init__(self, requested, available):
        self.requested = requested
        self.available = available
        super().__init__(
            f'Not enough free time on this day: {format_duration(requested)} requested, '
            f'{format_duration(available)} available.')


def format_duration(minutes):
    hours, mins = divmod(int(minutes), 60)
    if hours and mins:
        return f'{hours}h {mins}m'
    if hours:
        return f'{hours}h'
    return f'{mins}m'


def format_clock(minutes):
    return f'{int(minutes) // 60:02d}:{int(minutes) % 60:02d}'


def merge(intervals):
    """Sort intervals and join the ones that touch or overlap."""
    merged = []
    for start, end in sorted((s, e) for s, e in intervals if e > s):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def free_gaps(busy, work_start, work_end, lunch_start, lunch_end):
    """Free (start, end) blocks inside working hours, earliest first."""
    blocked = merge(list(busy) + [(lunch_start, lunch_end)])
    gaps = []
    cursor = work_start
    for start, end in blocked:
        if end <= work_start or start >= work_end:
            continue
        if start > cursor:
            gaps.append((cursor, min(start, work_end)))
        cursor = max(cursor, end)
    if cursor < work_end:
        gaps.append((cursor, work_end))
    return gaps


def free_minutes(busy, work_start, work_end, lunch_start, lunch_end):
    return sum(end - start for start, end in
               free_gaps(busy, work_start, work_end, lunch_start, lunch_end))


def arrange(duration_minutes, busy, work_start, work_end, lunch_start, lunch_end):
    """Return the (start, end) blocks a new entry should occupy."""
    duration_minutes = int(duration_minutes)
    if duration_minutes <= 0:
        raise ValueError('Duration must be more than zero.')

    gaps = free_gaps(busy, work_start, work_end, lunch_start, lunch_end)
    available = sum(end - start for start, end in gaps)
    if duration_minutes > available:
        raise NoCapacityError(duration_minutes, available)

    blocks = []
    remaining = duration_minutes
    for start, end in gaps:
        if remaining == 0:
            break
        used = min(remaining, end - start)
        blocks.append((start, start + used))
        remaining -= used
    return blocks
