"""Keep fixed agent/script choices, Markdown model mentions and role prose in sync with Models."""
import ast
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / 'instructions/CLAUDE.md'
MODES = ('Codex + Claude', 'Claude only', 'Codex only')
ADVISORS = 'Advisors'
MODEL_ID = re.compile(r'\b(?:gpt-\d[\w.-]*|gemini-\d[\w.-]*|claude-(?:opus|fable|haiku|sonnet)-\d[\w.-]*)\b')
DISPLAY_NAME = re.compile(r'\b(Opus|Fable|Haiku|Sonnet|Sol|Terra|Astra) (\d+(?:\.\d+)*)\b')
# Only add (repo-relative file, model ID) pairs for intentional historical examples.
MODEL_ALLOWLIST = set()
# A model named in rule prose: an ID, a versioned display name, `model: opus` or a bare Claude family.
MENTION = re.compile(r'(?P<id>' + MODEL_ID.pattern + r')|(?P<display>' + DISPLAY_NAME.pattern + r')'
                     r'|\bmodel:?\s*`?(?P<lower>opus|fable|haiku|sonnet)\b|\b(?P<bare>Opus|Fable|Haiku|Sonnet)\b')
# An effort word right after the model ("Opus 5.5 at xhigh", "`claude-opus-5-5` high").
EFFORT_AFTER = re.compile(r'`?\s+(?:at\s+)?`?(xhigh|high|medium|low|max)(?![\w-])')
# The effort for a `model: opus` mention: an `effort: high` field in the same sentence.
EFFORT_FIELD = re.compile(r'effort:\s*`?(xhigh|high|medium|low|max)(?![\w-])')
SENTENCE_END = re.compile(r'(?<=[.!?])\s+|\n\s*\n|\n(?=\s*(?:[-*+]|\d+\.|#+|\|)\s)')
CHROME_FALLBACK = re.compile(r'--fallback|`claude-chrome` fallback')
# Role phrases whose sentence ties a named model to a Models row: (phrase, rows as (role, modes)).
# `claude-chrome` runs the Claude only Chrome worker, and the fallback row only with --fallback.
ROLE_PHRASES = (
    (re.compile(r'`reviewer`'), lambda sentence: [('Authoritative reviewer', MODES)]),
    (re.compile(r'`advisor`'), lambda sentence: [(ADVISORS, MODES), ('Review tiebreaker', MODES)]),
    (re.compile(r'`scout`'), lambda sentence: [('Scout', MODES)]),
    (re.compile(r'`designer`'), lambda sentence: [('Designer', MODES), ('Designer when I ask for Fable', MODES),
                                                  ('3D art director', MODES), ('Product review', MODES)]),
    (re.compile(r'`claude-chrome`'), lambda sentence: [('Chrome worker', ('Claude only',))] + (
        [('claude-chrome fallback', ('Codex + Claude',))] if CHROME_FALLBACK.search(sentence) else [])),
)
# An agent file's description speaks for that agent's rows.
AGENT_ROLES = {'scout': '`scout`', 'designer': '`designer`', 'advisor': '`advisor`', 'reviewer': '`reviewer`'}


def table_match(text):
    section = re.search(r'^## Models\n(.*?)(?=^## |\Z)', text, re.M | re.S)
    if not section:
        raise AssertionError('instructions/CLAUDE.md: missing Models section')
    table = re.search(r'^\| Role \|.*(?:\n\|.*)+', section.group(1), re.M)
    if not table:
        raise AssertionError('instructions/CLAUDE.md: missing Models table')
    return section.start(1) + table.start(), section.start(1) + table.end()


def parse_models(text):
    start, end = table_match(text)
    lines = text[start:end].splitlines()
    cells = lambda line: [cell.strip().replace('`', '') for cell in line.strip('|').split('|')]
    if cells(lines[0]) != ['Role'] + list(MODES):
        raise AssertionError('Models table: expected Role and the three mode columns')
    rows = {}
    for line in lines[2:]:
        parts = cells(line)
        if len(parts) != 4 or parts[0] in rows:
            raise AssertionError('Models table: malformed or duplicate row: ' + line)
        rows[parts[0]] = dict(zip(MODES, parts[1:]))
    return rows


def choices(rows, role, mode='Codex + Claude'):
    cell = rows[role][mode]
    if cell == 'same':
        cell = rows[role]['Codex + Claude']
    pairs = re.findall('(' + MODEL_ID.pattern + r')`?\s+(high|xhigh|medium)\b', cell)
    if len(pairs) != len(MODEL_ID.findall(cell)):
        raise AssertionError('Models table: missing effort for {} / {}: {}'.format(role, mode, cell))
    if not pairs and cell != '—' and role != 'Main session (orchestrator)':
        raise AssertionError('Models table: missing model for {} / {}: {}'.format(role, mode, cell))
    return pairs


def assert_markdown_models(path, text, known):
    if path == 'instructions/CLAUDE.md':
        start, end = table_match(text)
        text = text[:start] + '\n' * text[start:end].count('\n') + text[end:]
    for number, line in enumerate(text.splitlines(), 1):
        mentions = [(match.group(), match.group()) for match in MODEL_ID.finditer(line)]
        for family, version in DISPLAY_NAME.findall(line):
            model = ('gpt-' + version + '-' + family.lower() if family in ('Sol', 'Terra', 'Astra')
                     else 'claude-' + family.lower() + '-' + version.replace('.', '-'))
            mentions.append((family + ' ' + version, model))
        for value, model in mentions:
            if model not in known and (path, model) not in MODEL_ALLOWLIST:
                raise AssertionError('{}:{}: {} disagrees with Models table ({} is not listed)'.format(
                    path, number, value, model))


def rule_files():
    """Rule files whose prose names models for roles (the Models table itself is blanked out)."""
    files = [*ROOT.glob('instructions/*.md'), *ROOT.glob('agents/*.md'),
             *ROOT.glob('skills/**/SKILL.md'), *ROOT.glob('skills/**/references/*.md')]
    return sorted(file.relative_to(ROOT).as_posix() for file in files)


def mention_model(match):
    if match.group('id'):
        return match.group('id')
    if match.group('display'):
        family, version = match.group('display').split(' ')
        return ('gpt-' + version + '-' + family.lower() if family in ('Sol', 'Terra', 'Astra')
                else 'claude-' + family.lower() + '-' + version.replace('.', '-'))
    return 'claude-' + (match.group('lower') or match.group('bare').lower())  # any version of the family


def same_model(mention, model):
    return model == mention or model.startswith(mention + '-')


def describe(pairs):
    return ', '.join('{} {}'.format(model, effort) for model, effort in pairs)


def role_prose_problems(path, text, rows):
    """List prose that pairs a model with an effort no row uses, or names a model its role phrase's row doesn't."""
    if path == 'instructions/CLAUDE.md':
        start, end = table_match(text)
        text = text[:start] + '\n' * text[start:end].count('\n') + text[end:]
    agent = re.fullmatch(r'agents/(\w+)\.md', path)
    if agent and agent.group(1) in AGENT_ROLES:
        # Let the description name its own agent, so its model mentions are checked against that row.
        text = re.sub(r'^(description:.*)$', lambda m: m.group(1) + ' ' + AGENT_ROLES[agent.group(1)] + '.',
                      text, count=1, flags=re.M)
    table_pairs = {pair for role in rows for mode in MODES for pair in choices(rows, role, mode)}
    problems = []
    bounds = [0] + [m.end() for m in SENTENCE_END.finditer(text)] + [len(text)]
    for start, end in zip(bounds, bounds[1:]):
        sentence = text[start:end]
        roles = [(phrase.search(sentence).group(), role_rows(sentence))
                 for phrase, role_rows in ROLE_PHRASES if phrase.search(sentence)]
        for match in MENTION.finditer(sentence):
            model = mention_model(match)
            after = EFFORT_AFTER.match(sentence, match.end())
            effort = after and after.group(1)
            phrase = sentence[match.start():after.end() if after else match.end()]
            field = not effort and match.group('lower') and EFFORT_FIELD.search(sentence)
            if field:
                effort, phrase = field.group(1), phrase + ' ... ' + field.group()
            where = '{}:{}: "{}"'.format(path, text.count('\n', 0, start + match.start()) + 1, phrase)
            if effort and not any(same_model(model, m) and effort == e for m, e in table_pairs):
                listed = sorted({(m, e) for m, e in table_pairs if same_model(model, m)})
                problems.append('{}: Models table says no role uses {} at {} (it lists {})'.format(
                    where, model, effort, describe(listed) or 'no such model'))
                continue
            for role_phrase, role_modes in roles:
                allowed = {pair for role, modes in role_modes for mode in modes
                           for pair in choices(rows, role, mode)}
                if not any(same_model(model, m) and effort in (None, e) for m, e in allowed):
                    says = '; '.join('{} ({}) is {}'.format(role, mode, describe(choices(rows, role, mode)) or '—')
                                     for role, modes in role_modes for mode in modes)
                    problems.append('{} with {}: Models table says {}'.format(where, role_phrase, says))
    return problems


def script_constants(path, names):
    """Read literal constants, including the advisor tuple, without importing helpers."""
    values = {}

    def literal(node):
        if isinstance(node, ast.Name):
            return values[node.id]
        if isinstance(node, ast.Tuple):
            return tuple(literal(item) for item in node.elts)
        return ast.literal_eval(node)

    for node in ast.parse((ROOT / path).read_text()).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in names:
                    values[target.id] = literal(node.value)
    if set(values) != set(names):
        raise AssertionError('{}: missing constants {}'.format(path, set(names) - set(values)))
    return values


class ModelTableTest(unittest.TestCase):
    def setUp(self):
        self.rows = parse_models(RULES.read_text())
        self.known = {model for role in self.rows for mode in MODES
                      for model, effort in choices(self.rows, role, mode)}

    def test_roles_and_advisor_counts(self):
        required = {'Main session (orchestrator)', 'Implementation', 'Tests and mechanical work', 'Chrome worker',
                    'claude-chrome fallback', 'Scout', 'Designer', '3D builder', '3D art director',
                    'Designer when I ask for Fable', ADVISORS, 'Authoritative reviewer',
                    'Review tiebreaker', 'Complex work', 'Product review', 'Server-side implementation',
                    'Performance and code reduction'}
        self.assertEqual(set(self.rows), required)
        for mode, count in zip(MODES, (4, 3, 2)):
            self.assertEqual(len(choices(self.rows, ADVISORS, mode)), count, mode)

    def test_astra_led(self):
        astra = parse_models((ROOT / 'instructions/modes/astra-led.md').read_text())
        self.assertEqual(set(astra), set(self.rows) - {'Server-side implementation'})
        for mode in MODES:
            for role in astra:
                choices(astra, role, mode)
            for role in (ADVISORS, 'Authoritative reviewer', 'Performance and code reduction'):
                self.assertEqual(choices(astra, role, mode), choices(self.rows, role, mode))
            self.assertEqual(choices(astra, '3D art director', mode), choices(astra, 'Product review', mode))
            self.assertEqual(choices(astra, '3D builder', mode), choices(astra, 'Designer', mode))
        for mode in ('Codex + Claude', 'Codex only'):
            self.assertEqual(choices(astra, 'Implementation', mode), choices(astra, 'Tests and mechanical work', mode))
            self.assertEqual(choices(astra, 'Main session (orchestrator)', mode), choices(astra, 'Designer', mode))

    def test_agent_frontmatter(self):
        roles = {'scout': ('Scout', 'Codex + Claude'), 'designer': ('Designer', 'Claude only'),
                 'advisor': (ADVISORS, 'Codex + Claude'),
                 'worker': ('Implementation', 'Claude only'),
                 'reviewer': ('Authoritative reviewer', 'Claude only')}
        self.assertEqual({file.stem for file in (ROOT / 'agents').glob('*.md')}, set(roles))
        for name, (role, mode) in roles.items():
            path = 'agents/' + name + '.md'
            frontmatter = (ROOT / path).read_text().split('---', 2)[1]
            fields = dict(re.findall(r'^(model|effort):\s*(\S+)\s*$', frontmatter, re.M))
            self.assertEqual((fields['model'], fields['effort']), choices(self.rows, role, mode)[0],
                             '{}: model/effort disagrees with {} / {}'.format(path, role, mode))
        for role in ('Implementation', 'Tests and mechanical work'):
            self.assertEqual(choices(self.rows, role), choices(self.rows, role, 'Claude only'))
        self.assertEqual(choices(self.rows, 'Tests and mechanical work', 'Codex only'),
                         choices(self.rows, 'Implementation', 'Codex only'))
        # The Claude only Review tiebreaker is the advisor agent's default model.
        advisor = (ROOT / 'agents/advisor.md').read_text().split('---', 2)[1]
        self.assertEqual(re.search(r'^model:\s*(\S+)', advisor, re.M).group(1),
                         choices(self.rows, 'Review tiebreaker', 'Claude only')[0][0],
                         'Claude only Review tiebreaker must be the advisor default model')

    def test_script_constants(self):
        path = 'skills/delegate-work/scripts/run_worker.py'
        # The Codex CLI worker runs Terra Chrome tasks and the Astra advisor.
        values = script_constants(path, ('CHROME_MODEL', 'CHROME_REASONING_EFFORT'))
        self.assertEqual((values['CHROME_MODEL'], values['CHROME_REASONING_EFFORT']),
                         choices(self.rows, 'Chrome worker')[0], path + ': CHROME disagrees with Models')
        for path, model, effort, role, mode in (
                ('skills/review-fix-loop/scripts/run_review_pass.py', 'REVIEW_MODEL',
                 'REVIEW_REASONING_EFFORT', 'Authoritative reviewer', 'Codex + Claude'),
                ('skills/review-fix-loop/scripts/run_review_pass.py', 'CODEX_REVIEW_MODEL',
                 'REVIEW_REASONING_EFFORT', 'Authoritative reviewer', 'Codex only'),
                ('skills/claude-chrome/scripts/run_chrome.py', 'MODEL', 'EFFORT', 'Chrome worker', 'Claude only'),
                ('skills/claude-chrome/scripts/run_chrome.py', 'FALLBACK_MODEL', 'FALLBACK_EFFORT',
                 'claude-chrome fallback', 'Codex + Claude'),
                ('skills/agent-chrome/scripts/run_agent_chrome.py', 'MODEL', 'EFFORT', 'Chrome worker', 'Claude only'),
                ('skills/agent-chrome/scripts/run_agent_chrome.py', 'FALLBACK_MODEL', 'FALLBACK_EFFORT',
                 'claude-chrome fallback', 'Codex + Claude')):
            values = script_constants(path, (model, effort))
            self.assertEqual((values[model], values[effort]), choices(self.rows, role, mode)[0],
                             path + ': model/effort disagrees with ' + role)

    def test_three_d_routes(self):
        for mode in MODES:
            self.assertEqual(choices(self.rows, '3D art director', mode),
                             choices(self.rows, 'Product review', mode), mode)
            self.assertEqual(choices(self.rows, 'Designer', mode), choices(self.rows, 'Complex work', mode))
            self.assertEqual(choices(self.rows, '3D builder', mode), choices(self.rows, 'Complex work', mode))
            model, effort = choices(self.rows, '3D builder', mode)[0]
            self.assertEqual(effort, 'xhigh', mode)
            self.assertEqual(model, choices(self.rows, 'Implementation', mode)[0][0], mode)

    def test_markdown_mentions(self):
        for file in sorted(ROOT.rglob('*.md')):
            if '.git' not in file.relative_to(ROOT).parts:
                assert_markdown_models(file.relative_to(ROOT).as_posix(), file.read_text(), self.known)

    def test_role_prose(self):
        problems = [problem for path in rule_files()
                    for problem in role_prose_problems(path, (ROOT / path).read_text(), self.rows)]
        self.assertEqual(problems, [], 'Rule prose disagrees with the Models table:\n' + '\n'.join(problems))

    def test_role_prose_catches_stale_lines(self):
        # Real lines from 67cee90 that went stale when 1140e13 moved the Claude only Chrome worker
        # to Sonnet and the Claude only reviewer to Opus high, checked against those rows as of 1140e13
        # so a later swap doesn't break this test.
        rows = {'Chrome worker': dict(zip(MODES, ('gpt-6.1-terra medium',
                                                  'claude-sonnet-5-5 high through claude-chrome', 'same'))),
                'claude-chrome fallback': dict(zip(MODES, ('claude-opus-5-5 high', 'same', '—'))),
                'Authoritative reviewer': dict(zip(MODES, ('gpt-6.1-sol high', 'claude-opus-5-5 high', 'same'))),
                # Another row uses Opus xhigh, so only the role check can catch the reviewer line.
                'Designer': dict(zip(MODES, ('claude-opus-5-5 xhigh', 'same', 'gpt-6.2-astra xhigh')))}
        chrome = ('Chrome worker \\(Claude only\\) is claude-sonnet-5-5 high$')
        reviewer = ('Authoritative reviewer \\(Codex \\+ Claude\\) is gpt-6\\.1-sol high; '
                    'Authoritative reviewer \\(Claude only\\) is claude-opus-5-5 high; ')
        for path, text, expected in (
                ('skills/delegate-work/SKILL.md',
                 'In Claude only mode, Chrome tasks use Opus through the `claude-chrome` skill. In Codex + Claude '
                 'mode, use that skill only with a reason: Codex is unavailable, Terra\'s Chrome route still fails '
                 'after the reference\'s `cua` fallback, or the user asks for Claude.',
                 r'skills/delegate-work/SKILL\.md:1: "Opus" with `claude-chrome`: Models table says ' + chrome),
                ('instructions/AGENTS.md',
                 'Use Opus through `claude-chrome` only when Codex is unavailable (including Claude only mode),\n'
                 'Terra\'s Chrome route still fails after the `cua` fallback in `chrome.md`, or the user asks for '
                 'Claude.',
                 r'instructions/AGENTS\.md:1: "Opus" with `claude-chrome`: Models table says ' + chrome),
                ('skills/review-fix-loop/SKILL.md',
                 '- **T3 Code:** keep authoritative Codex rounds on the CLI helper. Claude only mode uses a new '
                 'native `reviewer` agent each round, Opus 5.5 at xhigh, with snapshot fingerprints; do not '
                 'attempt Codex first. T3 advisory tasks cannot approve the loop.',
                 r'skills/review-fix-loop/SKILL\.md:1: "Opus 5\.5 at xhigh" with `reviewer`: Models table says '
                 + reviewer),
                ('x.md', 'Spawn a `reviewer` agent with `model: opus` and `effort: xhigh`.',
                 r'x\.md:1: "model: opus ... effort: xhigh" with `reviewer`: Models table says ' + reviewer)):
            problems = role_prose_problems(path, text, rows)
            self.assertEqual(len(problems), 1, problems)
            self.assertRegex(problems[0], expected)
        # The --fallback route may name Opus; a model/effort pair no row uses is flagged anywhere.
        self.assertEqual(role_prose_problems('x.md', 'Run `claude-chrome` with `--fallback` on Opus.', rows), [])
        self.assertRegex(role_prose_problems('x.md', 'Use Haiku at medium.', rows)[0],
                         r'x\.md:1: "Haiku at medium": Models table says no role uses claude-haiku at medium')

    def test_t3_json_examples(self):
        path = 'skills/delegate-work/references/t3-code.md'
        examples = re.findall(r'```json\n(.*?)\n```', (ROOT / path).read_text(), re.S)
        routes = [('Implementation', 'Codex only', 'antigravity', 'thought_level'),
                  ('Implementation', 'Codex + Claude', 'claudeAgent', 'effort'),
                  ('Tests and mechanical work', 'Codex + Claude', 'claudeAgent', 'effort')]
        self.assertEqual(len(examples), len(routes), path)
        for example, (role, mode, provider, option) in zip(examples, routes):
            target = json.loads(example)['target']
            self.assertEqual(target['providerInstanceId'], provider)
            self.assertEqual((target['model'], target['options'][option]), choices(self.rows, role, mode)[0],
                             path + ': JSON model/effort disagrees with ' + role)

    def test_mismatch_is_rejected(self):
        path = 'skills/delegate-work/references/t3-code.md'
        text = (ROOT / path).read_text()
        model = choices(self.rows, 'Implementation')[0][0]
        # Mutate real example text in memory; leave the checkout untouched.
        bad_model = model + '-wrong'
        with self.assertRaisesRegex(AssertionError, re.escape(path) + r':\d+: ' + re.escape(bad_model)):
            assert_markdown_models(path, text.replace(model, bad_model), self.known)
        with self.assertRaisesRegex(AssertionError, 'Astra 0.0 disagrees'):
            assert_markdown_models('scratch.md', 'Astra 0.0', self.known)


if __name__ == '__main__':
    unittest.main()
