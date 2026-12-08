"""Turns the flat list of issues in a Jira space into Project -> Tasks.

How the levels map:

  Space      a Jira "project", e.g. ICT (Creatio Team)
  Project    a top-level issue in the space, e.g. ICT-82
  Task       anything underneath a project, e.g. ICT-290 > ICT-293.
             Time is logged against these.

A top-level issue counts as a project when it has work underneath it, or when
its issue type sits above Epic in Jira's hierarchy. Top-level issues that are
neither (a lone task such as "Internal Meeting") are collected under
"Not under a project" so time can still be logged against them.

Each issue is a dict: {'key', 'name', 'parent' (key or None), 'level', 'done'}.
`level` is Jira's hierarchy level: 0 task, 1 epic, 2 and up above epic.
"""

from collections import defaultdict

OTHER = '_other'
OTHER_NAME = 'Not under a project'


def build_tree(issues):
    """Return the projects of a space, each with its tasks in groups."""
    by_key = {issue['key']: issue for issue in issues}
    children = defaultdict(list)
    roots = []
    for issue in issues:                      # keeps the order Jira returned
        parent = issue.get('parent')
        if parent and parent in by_key and parent != issue['key']:
            children[parent].append(issue)
        else:
            roots.append(issue)

    def item(issue, depth):
        return {'code': issue['key'], 'name': issue['name'],
                'done': bool(issue.get('done')), 'depth': depth}

    def descendants(issue, depth, seen):
        found = []
        for child in children[issue['key']]:
            if child['key'] in seen:          # guards against a parent loop
                continue
            seen.add(child['key'])
            found.append(item(child, depth))
            found += descendants(child, depth + 1, seen)
        return found

    projects, loose_roots = [], []
    for root in roots:
        if children[root['key']] or (root.get('level') or 0) >= 2:
            projects.append(root)
        else:
            loose_roots.append(root)

    tree = []
    for project in projects:
        groups = []
        direct = children[project['key']]
        single = [item(child, 0) for child in direct if not children[child['key']]]
        if single:
            groups.append({'label': f"Directly under {project['key']}", 'items': single})
        for child in direct:
            if children[child['key']]:
                seen = {project['key'], child['key']}
                groups.append({
                    'label': f"{child['key']} - {child['name']}",
                    'items': [item(child, 0)] + descendants(child, 1, seen)})
        tree.append({'code': project['key'], 'name': project['name'],
                     'done': bool(project.get('done')), 'groups': groups})

    if loose_roots:
        tree.append({'code': OTHER, 'name': OTHER_NAME, 'done': False, 'groups': [{
            'label': 'Items in this space',
            'items': [item(issue, 0) for issue in loose_roots]}]})
    return tree


def find_project(tree, project_code):
    return next((p for p in tree if p['code'] == project_code), None)


def task_codes(project):
    return {i['code'] for group in project['groups'] for i in group['items']}
