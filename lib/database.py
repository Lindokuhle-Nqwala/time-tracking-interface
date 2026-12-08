"""SQLite storage for the Time Tracking Interface.

Six tables:
  users        who logged the time
  projects     Jira projects
  codes        the issues (tasks, meetings, training) time is logged against
  time_entries what the user typed into the form
  work_logs    the block(s) each entry was arranged into, and whether each
               block has been sent to Jira or Tempo
  favourites   codes a user starred so they are listed first
"""

import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id    TEXT    NOT NULL UNIQUE,
    display_name  TEXT    NOT NULL,
    email         TEXT,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS projects (
    project_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    jira_key      TEXT    NOT NULL UNIQUE,
    name          TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS codes (
    code_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id    INTEGER NOT NULL REFERENCES projects(project_id),
    code          TEXT    NOT NULL,
    name          TEXT    NOT NULL,
    type          TEXT    NOT NULL DEFAULT 'tasks'
                  CHECK (type IN ('tasks', 'meetings', 'training')),
    UNIQUE (project_id, code)
);

CREATE TABLE IF NOT EXISTS time_entries (
    entry_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL REFERENCES users(user_id),
    code_id          INTEGER NOT NULL REFERENCES codes(code_id),
    entry_date       TEXT    NOT NULL,
    duration_minutes INTEGER NOT NULL CHECK (duration_minutes > 0),
    notes            TEXT    NOT NULL DEFAULT '',
    created_at       TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS work_logs (
    worklog_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id         INTEGER NOT NULL REFERENCES time_entries(entry_id) ON DELETE CASCADE,
    segment_index    INTEGER NOT NULL,
    start_minute     INTEGER NOT NULL,
    end_minute       INTEGER NOT NULL CHECK (end_minute > start_minute),
    target           TEXT    NOT NULL CHECK (target IN ('jira', 'tempo', 'none')),
    sync_status      TEXT    NOT NULL DEFAULT 'pending'
                     CHECK (sync_status IN ('pending', 'synced', 'failed', 'local')),
    external_id      TEXT,
    error            TEXT,
    synced_at        TEXT,
    UNIQUE (entry_id, segment_index)
);

CREATE TABLE IF NOT EXISTS favourites (
    favourite_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES users(user_id),
    code_id       INTEGER NOT NULL REFERENCES codes(code_id),
    created_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, code_id)
);

CREATE INDEX IF NOT EXISTS idx_entries_user_date ON time_entries (user_id, entry_date);
CREATE INDEX IF NOT EXISTS idx_worklogs_entry ON work_logs (entry_id);
"""


class Database:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys = ON')
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def init_schema(self):
        with self.connect() as db:
            db.executescript(SCHEMA)

    # -- reference data -----------------------------------------------------

    def upsert_user(self, account_id, display_name, email=''):
        with self.connect() as db:
            db.execute(
                """INSERT INTO users (account_id, display_name, email) VALUES (?, ?, ?)
                   ON CONFLICT (account_id) DO UPDATE
                   SET display_name = excluded.display_name, email = excluded.email""",
                (account_id, display_name, email))
            return db.execute('SELECT user_id FROM users WHERE account_id = ?',
                              (account_id,)).fetchone()['user_id']

    def upsert_project(self, jira_key, name):
        with self.connect() as db:
            db.execute(
                """INSERT INTO projects (jira_key, name) VALUES (?, ?)
                   ON CONFLICT (jira_key) DO UPDATE SET name = excluded.name""",
                (jira_key, name))
            return db.execute('SELECT project_id FROM projects WHERE jira_key = ?',
                              (jira_key,)).fetchone()['project_id']

    def upsert_code(self, project_id, code, name, code_type='tasks'):
        with self.connect() as db:
            db.execute(
                """INSERT INTO codes (project_id, code, name, type) VALUES (?, ?, ?, ?)
                   ON CONFLICT (project_id, code) DO UPDATE
                   SET name = excluded.name, type = excluded.type""",
                (project_id, code, name, code_type))
            return db.execute(
                'SELECT code_id FROM codes WHERE project_id = ? AND code = ?',
                (project_id, code)).fetchone()['code_id']

    def find_project(self, jira_key):
        with self.connect() as db:
            row = db.execute('SELECT * FROM projects WHERE jira_key = ?',
                             (jira_key,)).fetchone()
            return dict(row) if row else None

    def find_code(self, project_id, code):
        with self.connect() as db:
            row = db.execute('SELECT * FROM codes WHERE project_id = ? AND code = ?',
                             (project_id, code)).fetchone()
            return dict(row) if row else None

    # -- time entries -------------------------------------------------------

    def create_entry(self, user_id, code_id, entry_date, duration_minutes, notes,
                     blocks, target):
        """Save an entry and its arranged blocks in one transaction."""
        status = 'local' if target == 'none' else 'pending'
        with self.connect() as db:
            cursor = db.execute(
                """INSERT INTO time_entries
                   (user_id, code_id, entry_date, duration_minutes, notes)
                   VALUES (?, ?, ?, ?, ?)""",
                (user_id, code_id, entry_date, duration_minutes, notes))
            entry_id = cursor.lastrowid
            db.executemany(
                """INSERT INTO work_logs
                   (entry_id, segment_index, start_minute, end_minute, target, sync_status)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [(entry_id, index, start, end, target, status)
                 for index, (start, end) in enumerate(blocks)])
            return entry_id

    def mark_synced(self, worklog_id, external_id):
        with self.connect() as db:
            db.execute(
                """UPDATE work_logs SET sync_status = 'synced', external_id = ?,
                   error = NULL, synced_at = datetime('now') WHERE worklog_id = ?""",
                (external_id, worklog_id))

    def mark_failed(self, worklog_id, error):
        with self.connect() as db:
            db.execute(
                "UPDATE work_logs SET sync_status = 'failed', error = ? WHERE worklog_id = ?",
                (error, worklog_id))

    def delete_segment(self, worklog_id):
        with self.connect() as db:
            db.execute('DELETE FROM work_logs WHERE worklog_id = ?', (worklog_id,))

    def update_segment_times(self, worklog_id, start_minute, end_minute):
        with self.connect() as db:
            db.execute('UPDATE work_logs SET start_minute = ?, end_minute = ? WHERE worklog_id = ?',
                       (start_minute, end_minute, worklog_id))

    def refresh_entry(self, entry_id):
        """After blocks changed: fix the entry's duration, or remove it if none are left."""
        with self.connect() as db:
            total = db.execute(
                'SELECT COALESCE(SUM(end_minute - start_minute), 0) AS minutes '
                'FROM work_logs WHERE entry_id = ?', (entry_id,)).fetchone()['minutes']
            if total == 0:
                db.execute('DELETE FROM time_entries WHERE entry_id = ?', (entry_id,))
            else:
                db.execute('UPDATE time_entries SET duration_minutes = ? WHERE entry_id = ?',
                           (total, entry_id))

    def _entries(self, db, where, params):
        rows = db.execute(
            f"""SELECT e.entry_id, e.entry_date, e.duration_minutes, e.notes, e.created_at,
                       c.code, c.name AS code_name, c.type AS code_type,
                       p.jira_key AS project_key, p.name AS project_name
                FROM time_entries e
                JOIN codes c ON c.code_id = e.code_id
                JOIN projects p ON p.project_id = c.project_id
                WHERE {where}
                ORDER BY e.entry_id""", params).fetchall()
        entries = []
        for row in rows:
            entry = dict(row)
            entry['segments'] = [dict(s) for s in db.execute(
                """SELECT worklog_id, segment_index, start_minute, end_minute, target,
                          sync_status, external_id, error, synced_at
                   FROM work_logs WHERE entry_id = ? ORDER BY segment_index""",
                (row['entry_id'],)).fetchall()]
            entries.append(entry)
        return entries

    def get_entry(self, entry_id, user_id):
        with self.connect() as db:
            found = self._entries(db, 'e.entry_id = ? AND e.user_id = ?',
                                  (entry_id, user_id))
            return found[0] if found else None

    def get_entries_for_date(self, user_id, entry_date):
        with self.connect() as db:
            return self._entries(db, 'e.user_id = ? AND e.entry_date = ?',
                                 (user_id, entry_date))

    # -- favourites ---------------------------------------------------------

    def get_favourites(self, user_id):
        with self.connect() as db:
            return [dict(r) for r in db.execute(
                """SELECT p.jira_key AS project_key, p.name AS project_name,
                          c.code, c.name AS code_name
                   FROM favourites f
                   JOIN codes c ON c.code_id = f.code_id
                   JOIN projects p ON p.project_id = c.project_id
                   WHERE f.user_id = ?
                   ORDER BY f.favourite_id""", (user_id,)).fetchall()]

    def add_favourite(self, user_id, code_id):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO favourites (user_id, code_id) VALUES (?, ?)',
                       (user_id, code_id))

    def remove_favourite(self, user_id, code_id):
        with self.connect() as db:
            db.execute('DELETE FROM favourites WHERE user_id = ? AND code_id = ?',
                       (user_id, code_id))

    # -- reporting ----------------------------------------------------------

    def summary(self, user_id, date_from, date_to):
        """Minutes logged per project and per day in a date range."""
        with self.connect() as db:
            by_project = db.execute(
                """SELECT p.jira_key AS project_key, p.name AS project_name,
                          SUM(e.duration_minutes) AS minutes, COUNT(*) AS entries
                   FROM time_entries e
                   JOIN codes c ON c.code_id = e.code_id
                   JOIN projects p ON p.project_id = c.project_id
                   WHERE e.user_id = ? AND e.entry_date BETWEEN ? AND ?
                   GROUP BY p.project_id ORDER BY minutes DESC""",
                (user_id, date_from, date_to)).fetchall()
            by_day = db.execute(
                """SELECT entry_date, SUM(duration_minutes) AS minutes, COUNT(*) AS entries
                   FROM time_entries
                   WHERE user_id = ? AND entry_date BETWEEN ? AND ?
                   GROUP BY entry_date ORDER BY entry_date""",
                (user_id, date_from, date_to)).fetchall()
            return {'byProject': [dict(r) for r in by_project],
                    'byDay': [dict(r) for r in by_day]}
