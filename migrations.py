"""Creates the database tables and loads the projects and codes from data/.

Run with:  python migrations.py
Safe to run more than once: existing rows are updated, not duplicated.
(The server also creates the tables on start-up if they are missing.)
"""

import json
import os

from config import Config
from lib.database import Database


def migrate(cfg):
    db = Database(cfg.DATABASE_PATH)
    db.init_schema()

    with open(os.path.join(cfg.DATA_DIR, 'projects.json'), encoding='utf-8') as handle:
        projects = json.load(handle)['projects']
    with open(os.path.join(cfg.DATA_DIR, 'codes.json'), encoding='utf-8') as handle:
        codes = json.load(handle)

    project_ids = {}
    for project in projects:
        name = (f"{project['spaceName']} - other work" if project.get('other')
                else project['name'])
        project_ids[project['key']] = db.upsert_project(project['key'], name)

    code_count = 0
    for project_key, items in codes.items():
        project_id = project_ids.get(project_key) or db.upsert_project(project_key, project_key)
        for item in items:
            db.upsert_code(project_id, item['code'], item['name'], item.get('group', 'tasks'))
            code_count += 1
    return len(project_ids), code_count


if __name__ == '__main__':
    config = Config.from_env()
    project_total, code_total = migrate(config)
    print(f'Database ready: {config.DATABASE_PATH}')
    print(f'  {project_total} projects and {code_total} codes loaded from data/')
