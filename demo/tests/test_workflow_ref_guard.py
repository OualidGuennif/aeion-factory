"""Dispatchable GitHub workflows give a write-scoped token only to jobs that run on main.

A `workflow_dispatch` run uses the workflow file and the code of whatever ref is dispatched, so every
job that can hold a write-scoped `GITHUB_TOKEN` must carry a job-level `if:` that requires
`github.ref == 'refs/heads/main'`. The checker-image re-pin path keeps repository code out of its
write job. The reader below covers the block-YAML subset these workflows use and refuses anything
else, so an unreadable workflow fails the check instead of passing it.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / '.github/workflows'
FIXTURES = Path(__file__).resolve().parent / 'fixtures/workflows'
MAIN_GUARD = "github.ref == 'refs/heads/main'"
KEY_RE = re.compile(r"""^(?P<key>"[^"]*"|'[^']*'|[^\s'"#{\[\]&*!|>%@`-][^:#]*?|-[^\s:#][^:#]*?)\s*:(?:\s+|$)(?P<rest>.*)$""")
# A command word that would run repository files: an interpreter, a build tool, or a repo path.
REPO_CODE_RE = re.compile(r'(?:^|[\s;&|(])(?:python3?|npm|npx|node|bash|sh|source|make|\.|tools/\S*|demo/\S*|\./\S*)(?=\s|$)',
                          re.MULTILINE)
BLOCK_SCALARS = {'|', '|-', '|+', '>', '>-', '>+'}


class WorkflowSyntaxError(ValueError):
    pass


def _indent(line):
    stripped = line.lstrip(' ')
    if stripped.startswith('\t'):
        raise WorkflowSyntaxError(f'tab indentation: {line!r}')
    return len(line) - len(stripped)


def _strip_comment(text):
    quote = None
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = None
        elif char in '\'"' and (index == 0 or text[index - 1] in ' \t:[{,'):
            quote = char
        elif char == '#' and (index == 0 or text[index - 1] in ' \t'):
            return text[:index].rstrip()
    return text.rstrip()


def _split_flow(body):
    parts, depth, quote, start = [], 0, None, 0
    for index, char in enumerate(body):
        if quote:
            if char == quote:
                quote = None
        elif char in '\'"':
            quote = char
        elif char in '[{':
            depth += 1
        elif char in ']}':
            depth -= 1
        elif char == ',' and depth == 0:
            parts.append(body[start:index])
            start = index + 1
    tail = body[start:]
    if tail.strip():
        parts.append(tail)
    return [part.strip() for part in parts]


def _scalar(text):
    text = text.strip()
    if not text:
        return ''
    if text[0] in '&*!%@`?':
        raise WorkflowSyntaxError(f'unsupported YAML construct: {text!r}')
    if text.startswith('{'):
        if not text.endswith('}'):
            raise WorkflowSyntaxError(f'multi-line flow mapping: {text!r}')
        result = {}
        for part in _split_flow(text[1:-1]):
            match = KEY_RE.match(part)
            if not match:
                raise WorkflowSyntaxError(f'unreadable flow mapping entry: {part!r}')
            result[_scalar(match['key'])] = _scalar(match['rest']) if match['rest'] else None
        return result
    if text.startswith('['):
        if not text.endswith(']'):
            raise WorkflowSyntaxError(f'multi-line flow sequence: {text!r}')
        return [_scalar(part) for part in _split_flow(text[1:-1])]
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if len(text) >= 2 and text[0] == text[-1] == '"':
        if '\\' in text:
            raise WorkflowSyntaxError(f'escaped double-quoted scalar: {text!r}')
        return text[1:-1]
    if text[0] in '\'"':
        raise WorkflowSyntaxError(f'unterminated or multi-line quoted scalar: {text!r}')
    return text


class _Reader:
    def __init__(self, text):
        self.lines = text.splitlines()
        self.index = 0

    def _skip(self):
        while self.index < len(self.lines):
            stripped = self.lines[self.index].strip()
            if stripped and not stripped.startswith('#'):
                return True
            self.index += 1
        return False

    def document(self):
        if not self._skip():
            raise WorkflowSyntaxError('empty workflow')
        if self.lines[self.index].strip() in ('---', '...'):
            raise WorkflowSyntaxError('document markers are not supported')
        result = self._mapping(_indent(self.lines[self.index]))
        if self._skip():
            raise WorkflowSyntaxError(f'unexpected line: {self.lines[self.index]!r}')
        if not isinstance(result, dict) or not result:
            raise WorkflowSyntaxError('a workflow is a non-empty mapping')
        return result

    def _mapping(self, indent):
        result = {}
        while self._skip():
            line = self.lines[self.index]
            current = _indent(line)
            if current < indent or (current == indent and line[indent:].startswith('-')):
                break
            if current > indent:
                raise WorkflowSyntaxError(f'unexpected indentation: {line!r}')
            match = KEY_RE.match(line[indent:])
            if not match:
                raise WorkflowSyntaxError(f'not a mapping entry: {line!r}')
            key = _scalar(match['key'])
            if key in result:
                raise WorkflowSyntaxError(f'duplicate key {key!r}')
            self.index += 1
            result[key] = self._value(match['rest'], indent)
        return result

    def _sequence(self, indent):
        items = []
        while self._skip():
            line = self.lines[self.index]
            current = _indent(line)
            if current < indent or not line[indent:].startswith('-'):
                if current > indent:
                    raise WorkflowSyntaxError(f'unexpected indentation: {line!r}')
                break
            if current > indent:
                raise WorkflowSyntaxError(f'unexpected indentation: {line!r}')
            after = line[indent + 1:]
            if after and not after.startswith(' '):
                raise WorkflowSyntaxError(f'not a sequence entry: {line!r}')
            content = after.lstrip(' ')
            if not _strip_comment(content):
                self.index += 1
                items.append(self._value('', indent))
            elif KEY_RE.match(content):
                item_indent = indent + 1 + len(after) - len(content)
                self.lines[self.index] = ' ' * item_indent + content
                items.append(self._mapping(item_indent))
            else:
                self.index += 1
                items.append(self._value(content, indent))
        return items

    def _value(self, rest, indent):
        rest = _strip_comment(rest)
        if rest in BLOCK_SCALARS:
            return self._block_scalar(indent)
        if rest and rest[0] in '|>':
            raise WorkflowSyntaxError(f'unsupported block scalar header: {rest!r}')
        if rest:
            value = _scalar(rest)
            if self._skip() and _indent(self.lines[self.index]) > indent:
                raise WorkflowSyntaxError(f'multi-line plain scalar: {self.lines[self.index]!r}')
            return value
        if not self._skip():
            return None
        line = self.lines[self.index]
        current = _indent(line)
        if current > indent:
            return self._sequence(current) if line[current:].startswith('-') else self._mapping(current)
        if current == indent and line[indent:].startswith('-'):
            return self._sequence(indent)
        return None

    def _block_scalar(self, indent):
        body = []
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if line.strip() and _indent(line) <= indent:
                break
            body.append(line)
            self.index += 1
        return '\n'.join(body)


def load_workflow(text):
    return _Reader(text).document()


def triggers(workflow):
    on = workflow.get('on', workflow.get('true'))
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return set(on)
    if isinstance(on, dict):
        return set(on)
    raise WorkflowSyntaxError('workflow has no readable "on" trigger')


def grants_write(permissions):
    if isinstance(permissions, str):
        return permissions == 'write-all'
    if isinstance(permissions, dict):
        return any(level == 'write' for level in permissions.values())
    raise WorkflowSyntaxError(f'unreadable permissions: {permissions!r}')


def job_can_write(workflow, job):
    if 'permissions' in job:
        return grants_write(job['permissions'])
    if 'permissions' in workflow:
        return grants_write(workflow['permissions'])
    return True  # the repository's default token, which may be write-scoped


def _top_level_operands(expression, operator):
    """Splits on a top-level operator; None when the other boolean operator is also top level."""
    other = '||' if operator == '&&' else '&&'
    parts, depth, quote, start, index = [], 0, False, 0, 0
    while index < len(expression):
        char = expression[index]
        if quote:
            if char == "'" and expression[index + 1:index + 2] == "'":
                index += 1  # an escaped quote inside a string literal
            elif char == "'":
                quote = False
        elif char == "'":
            quote = True
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
        elif depth == 0 and expression.startswith(operator, index):
            parts.append(expression[start:index])
            start = index + 2
            index += 1
        elif depth == 0 and expression.startswith(other, index):
            return None
        index += 1
    parts.append(expression[start:])
    return parts


def requires_main(condition):
    if not isinstance(condition, str):
        return False
    expression = condition.strip()
    if expression.startswith('${{') and expression.endswith('}}'):
        expression = expression[3:-2]
    conjuncts = _top_level_operands(expression, '&&')
    return conjuncts is not None and any(' '.join(part.split()) == MAIN_GUARD for part in conjuncts)


def unguarded_write_jobs(workflow):
    """Jobs that a dispatch on any ref could run with a write-scoped token."""
    if 'workflow_dispatch' not in triggers(workflow):
        return []
    jobs = workflow.get('jobs')
    if not isinstance(jobs, dict) or not jobs:
        raise WorkflowSyntaxError('workflow has no readable jobs')
    return sorted(name for name, job in jobs.items()
                  if job_can_write(workflow, job) and not requires_main(job.get('if')))


def workflow_files():
    return sorted(path for path in WORKFLOWS.iterdir() if path.suffix in ('.yml', '.yaml'))


def _job_steps(workflow, name):
    return workflow['jobs'][name]['steps']


class ReaderTests(unittest.TestCase):
    def test_reads_the_constructs_the_workflows_use(self):
        workflow = load_workflow(
            "on:\n  push:\n    branches: [main]\n    paths:\n      - 'a/**'  # c\n  workflow_dispatch:\n"
            "permissions: {}\njobs:\n  one:\n    if: vars.X == 'true'\n    steps:\n"
            "      - uses: x/y@abc # v1\n        with:\n          persist-credentials: false\n"
            "      - run: |\n          echo \"a: b\"\n\n          # not a comment\n"
            "      - name: n\n        env:\n          A: ${{ secrets.T }}\n")
        self.assertEqual(workflow['on'], {'push': {'branches': ['main'], 'paths': ['a/**']},
                                          'workflow_dispatch': None})
        self.assertEqual(workflow['permissions'], {})
        steps = workflow['jobs']['one']['steps']
        self.assertEqual(steps[0], {'uses': 'x/y@abc', 'with': {'persist-credentials': 'false'}})
        self.assertEqual(steps[1]['run'].split('\n')[0].strip(), 'echo "a: b"')
        self.assertIn('# not a comment', steps[1]['run'])
        self.assertEqual(steps[2]['env'], {'A': '${{ secrets.T }}'})

    def test_refuses_what_it_cannot_read(self):
        for text in ('on: push\njobs:\n  a: &anchor\n    runs-on: x\n',
                     'on: push\njobs:\n\ta:\n',
                     'on: push\njobs:\n  a:\n    if: a ==\n      b\n',
                     'on: push\non: pull_request\n',
                     ''):
            with self.subTest(text=text), self.assertRaises(WorkflowSyntaxError):
                load_workflow(text)

    def test_every_workflow_file_is_readable(self):
        files = workflow_files()
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=path.name):
                workflow = load_workflow(path.read_text())
                self.assertTrue(triggers(workflow))
                self.assertTrue(workflow['jobs'])


class MainOnlyWriteJobsTests(unittest.TestCase):
    def test_no_dispatchable_workflow_gives_an_unguarded_job_a_write_token(self):
        for path in workflow_files():
            with self.subTest(path=path.name):
                self.assertEqual(unguarded_write_jobs(load_workflow(path.read_text())), [])

    def test_the_checker_image_workflow_before_the_guard_fails(self):
        before = load_workflow((FIXTURES / 'checker-image-before-ref-guard.yml').read_text())
        self.assertEqual(unguarded_write_jobs(before), ['build-qualify-push', 'open-pin-pr'])

    def test_unguarded_write_workflows_fail(self):
        cases = {
            'job write permission': (
                "on:\n  workflow_dispatch:\njobs:\n  w:\n    permissions:\n      contents: write\n"
                "    runs-on: x\n    steps:\n      - run: true\n"),
            'workflow write permission': (
                "on: [push, workflow_dispatch]\npermissions:\n  issues: write\njobs:\n"
                "  w:\n    if: vars.ENABLED == 'true'\n    runs-on: x\n    steps:\n      - run: true\n"),
            'write-all': "on: workflow_dispatch\npermissions: write-all\njobs:\n  w:\n    runs-on: x\n",
            'default token': "on: workflow_dispatch\njobs:\n  w:\n    runs-on: x\n",
            'guard in a disjunction': (
                "on: workflow_dispatch\npermissions:\n  contents: write\njobs:\n  w:\n"
                "    if: github.ref == 'refs/heads/main' || vars.X == 'y'\n    runs-on: x\n"),
            'other branch': (
                "on: workflow_dispatch\npermissions:\n  contents: write\njobs:\n  w:\n"
                "    if: github.ref == 'refs/heads/develop'\n    runs-on: x\n"),
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                self.assertEqual(unguarded_write_jobs(load_workflow(text)), ['w'])

    def test_guarded_or_read_only_workflows_pass(self):
        cases = {
            'read-only dispatch': (
                "on:\n  workflow_dispatch:\npermissions:\n  contents: read\njobs:\n  r:\n    runs-on: x\n"),
            'no permissions at all': "on: workflow_dispatch\npermissions: {}\njobs:\n  r:\n    runs-on: x\n",
            'read-all': "on: workflow_dispatch\npermissions: read-all\njobs:\n  r:\n    runs-on: x\n",
            'job narrows the workflow': (
                "on: workflow_dispatch\npermissions:\n  contents: write\njobs:\n  r:\n"
                "    permissions:\n      contents: read\n    runs-on: x\n"),
            'guarded conjunction': (
                "on: workflow_dispatch\npermissions:\n  contents: write\njobs:\n  w:\n"
                "    if: ${{ github.ref == 'refs/heads/main' && (a || b) }}\n    runs-on: x\n"),
            'not dispatchable': (
                "on:\n  push:\n    branches: [main]\npermissions:\n  contents: write\njobs:\n  w:\n    runs-on: x\n"),
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                self.assertEqual(unguarded_write_jobs(load_workflow(text)), [])

    def test_the_outer_loop_keeps_its_enable_switch_behind_the_guard(self):
        outer = load_workflow((WORKFLOWS / 'outer-loop.yml').read_text())
        condition = outer['jobs']['outer']['if']
        self.assertTrue(requires_main(condition))
        self.assertIn("vars.OUTER_LOOP_ENABLED == 'true'", condition)
        self.assertFalse(requires_main("vars.OUTER_LOOP_ENABLED == 'true'"))


class CheckerImageRepinTests(unittest.TestCase):
    def setUp(self):
        self.workflow = load_workflow((WORKFLOWS / 'checker-image.yml').read_text())
        self.jobs = self.workflow['jobs']

    def test_every_checkout_in_a_write_job_drops_the_token(self):
        for name, job in self.jobs.items():
            if not job_can_write(self.workflow, job):
                continue
            for step in job['steps']:
                if str(step.get('uses', '')).startswith('actions/checkout@'):
                    with self.subTest(job=name):
                        self.assertEqual(step.get('with', {}).get('persist-credentials'), 'false')

    def test_the_before_fixture_fails_the_checkout_rule(self):
        before = load_workflow((FIXTURES / 'checker-image-before-ref-guard.yml').read_text())
        checkout = before['jobs']['open-pin-pr']['steps'][0]
        self.assertTrue(job_can_write(before, before['jobs']['open-pin-pr']))
        self.assertNotEqual(checkout.get('with', {}).get('persist-credentials'), 'false')

    def test_qualification_is_read_only_and_holds_no_token(self):
        job = self.jobs['qualify-pin']
        self.assertEqual(job['permissions'], {'contents': 'read'})
        self.assertEqual(job['needs'], 'build-qualify-push')
        for step in job['steps']:
            text = repr(step)
            self.assertNotIn('secrets.', text)
            self.assertNotIn('github.token', text)

    def test_the_write_job_runs_no_repository_code(self):
        job = self.jobs['open-pin-pr']
        self.assertEqual(job['permissions'], {'contents': 'write', 'pull-requests': 'write'})
        self.assertEqual(job['needs'], 'qualify-pin')
        steps = _job_steps(self.workflow, 'open-pin-pr')
        uses = [step['uses'] for step in steps if 'uses' in step]
        self.assertEqual([use.split('@')[0] for use in uses], ['actions/checkout'])
        for step in steps:
            script = step.get('run', '')
            self.assertIsNone(REPO_CODE_RE.search(script), step.get('name'))
        self.assertIn('core.hooksPath=/dev/null push', steps[-1]['run'])

    def test_only_the_final_write_step_sees_the_token(self):
        steps = _job_steps(self.workflow, 'open-pin-pr')
        for step in steps[:-1]:
            self.assertNotIn('secrets.', repr(step), step.get('name') or step.get('uses'))
        self.assertEqual(steps[-1]['env']['GH_TOKEN'], '${{ secrets.GITHUB_TOKEN }}')

    def test_both_jobs_apply_the_same_validated_re_pin(self):
        qualify = next(step for step in _job_steps(self.workflow, 'qualify-pin') if step.get('id') == 'pin')
        write = next(step for step in _job_steps(self.workflow, 'open-pin-pr') if step.get('id') == 'pin')
        self.assertEqual(qualify['run'], write['run'])
        self.assertEqual(qualify['name'], write['name'])
        for pattern in ('[0-9a-f]{64}$', "hex12_re='^[0-9a-f]{12}$'", '" = " M ${PIN_FILE}" ]',
                        '= "${PIN_FILE}" ]'):
            self.assertIn(pattern, write['run'])


if __name__ == '__main__':
    unittest.main()
