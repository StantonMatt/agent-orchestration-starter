"""Keep the Claude agent definitions' model and effort in line with the README Roles table."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODES = ('Codex + Claude (default)', 'Claude only', 'Codex only')
EFFORTS = r'(xhigh|high|medium|low)'
CLAUDE_MODEL = re.compile(r'`(claude-[\w.-]+)`(?:\s+at\s+' + EFFORTS + r')?')
# Agent name -> (Roles table row prefix, column whose first Claude model is the agent's default).
AGENT_ROWS = {
    'worker': ('Workers', 'Claude only'),
    'scout': ('Scouts', 'Codex + Claude (default)'),
    'designer': ('Designer', 'Codex + Claude (default)'),
    'advisor': ('Advisors', 'Codex + Claude (default)'),
    'reviewer': ('Authoritative reviewer', 'Claude only'),
}


def roles_table(readme):
    """Return {row label: {mode: cell}} from the README's Roles table."""
    section = re.search(r'^## Roles\n(.*?)(?=^## |\Z)', readme, re.M | re.S)
    if not section:
        raise AssertionError('README.md: missing Roles section')
    lines = [line for line in section.group(1).splitlines() if line.startswith('|')]
    cells = lambda line: [cell.strip() for cell in line.strip().strip('|').split('|')]
    if not lines or cells(lines[0]) != ['Role'] + list(MODES):
        raise AssertionError('README.md: Roles table needs Role and the three setup columns')
    rows = {}
    for line in lines[2:]:
        parts = cells(line)
        if len(parts) != 4 or parts[0] in rows:
            raise AssertionError('README.md: malformed or duplicate Roles row: ' + line)
        rows[parts[0]] = dict(zip(MODES, parts[1:]))
    return rows


def expected(rows, prefix, mode):
    """First Claude model and its effort in a cell; the row label's 'all <effort>' fills a missing effort."""
    matches = [label for label in rows if label.startswith(prefix)]
    if len(matches) != 1:
        raise AssertionError('README.md: expected one Roles row starting with {!r}, found {}'.format(prefix, matches))
    label = matches[0]
    cell = rows[label][mode]
    if cell == 'same':
        cell = rows[label][MODES[0]]
    found = CLAUDE_MODEL.search(cell)
    if not found:
        raise AssertionError('README.md: no Claude model in {} / {}: {}'.format(label, mode, cell))
    effort = found.group(2) or (re.search(r'\ball ' + EFFORTS + r'\b', label) or [None, None])[1]
    if not effort:
        raise AssertionError('README.md: no effort for {} / {}: {}'.format(label, mode, cell))
    return found.group(1), effort


def frontmatter(path):
    text = path.read_text()
    block = re.match(r'---\n(.*?)\n---\n', text, re.S)
    if not block:
        raise AssertionError('{}: missing frontmatter'.format(path.name))
    return dict(line.split(':', 1) for line in block.group(1).splitlines() if ':' in line)


def problems(root=ROOT):
    rows = roles_table((root / 'README.md').read_text())
    agents = {path.stem: path for path in (root / 'agents').glob('*.md')}
    found = []
    if set(agents) != set(AGENT_ROWS):
        found.append('agents/: expected {}, found {}'.format(sorted(AGENT_ROWS), sorted(agents)))
    for name, (prefix, mode) in sorted(AGENT_ROWS.items()):
        if name not in agents:
            continue
        model, effort = expected(rows, prefix, mode)
        fields = {key.strip(): value.strip() for key, value in frontmatter(agents[name]).items()}
        actual = (fields.get('model'), fields.get('effort'))
        if actual != (model, effort):
            found.append('agents/{}.md: model/effort {} {}, but the README Roles table says {} {}'.format(
                name, actual[0], actual[1], model, effort))
    return found


class ModelTableTest(unittest.TestCase):
    def test_agents_match_roles_table(self):
        self.assertEqual(problems(), [])


if __name__ == '__main__':
    unittest.main()
