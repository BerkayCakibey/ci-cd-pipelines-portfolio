from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
ARN = "arn:aws:ecs:eu-central-1:123456789012:task-definition/app:41"
MOCK = r'''
aws() {
  echo "$2" >> calls
  case "$2" in
    describe-services)
      [[ "$*" == *"--cluster cluster"* && "$*" == *"--services service"* ]] || return 91
      [[ "$CASE" != cli-error ]] || return 92
      printf '%s\n' "$SERVICE_JSON"
      ;;
    describe-task-definition)
      shift 2
      [[ "$1" == --task-definition ]] || return 93
      case "$2" in
        "$ARN") memory=512; revision=41 ;;
        app) memory="$LATEST_MEMORY"; revision="$LATEST" ;;
        *) return 94 ;;
      esac
      printf '{"memory":"%s","revision":%s,"containerDefinitions":[{"name":"app","image":"old"},{"name":"side","image":"side"}]}\n' "$memory" "$revision"
      ;;
    *) return 95 ;;
  esac
}
'''


class EcsTemplates(unittest.TestCase):
    def test_service_revision(self):
        paths = sorted(ROOT.glob('*/*ECS-Deployment.yaml'))
        self.assertEqual(len(paths), 5)
        for path in paths:
            template = path.read_text()
            fetch = next(step for step in template.split('      - ') if 'aws ecs describe-task-definition' in step)
            script = fetch.split('run: |\n')[1]
            render = next(step for step in template.split('      - ') if 'amazon-ecs-render-task-definition@' in step)
            filename = re.search(r'^          task-definition: (.+)$', render, re.M)[1]
            inputs = dict(re.findall(r'^          ([a-z-]+): \$\{\{ env\.(\w+) \}\}$', render, re.M))
            values = {'CONTAINER_NAME': 'app', 'IMAGE_URI': 'new-image'}
            deploy = next(step for step in template.split('      - ') if 'amazon-ecs-deploy-task-definition@' in step)
            render_id = re.search(r'^        id: (.+)$', render, re.M)[1]
            self.assertIn('steps.' + render_id + '.outputs.task-definition', deploy)
            self.assertNotIn('if: always()', render + deploy)
            for scenario, response in {
                'rollback': {'services': [{'taskDefinition': ARN}], 'failures': []},
                'latest': {'services': [{'taskDefinition': ARN}], 'failures': []},
                'missing': {'services': [], 'failures': []},
                'failure': {'services': [{'taskDefinition': ARN}], 'failures': [{}]},
                'empty': {'services': [{'taskDefinition': ''}], 'failures': []},
                'invalid': {'services': [{'taskDefinition': 'app'}], 'failures': []},
                'bad-json': None, 'cli-error': None,
            }.items():
                with self.subTest(template=path.name, scenario=scenario), TemporaryDirectory(dir=ROOT) as work:
                    env = dict(os.environ, CASE=scenario, ARN=ARN, ECS_CLUSTER_NAME='cluster',
                               ECS_SERVICE_NAME='service', TASK_DEFINITION_FAMILY='app',
                               LATEST='41' if scenario == 'latest' else '42',
                               LATEST_MEMORY='512' if scenario == 'latest' else '2048',
                               SERVICE_JSON=json.dumps(response) if response else 'broken')
                    result = subprocess.run(['bash', '-eo', 'pipefail', '-c', MOCK + script],
                                            cwd=work, env=env, capture_output=True)
                    calls = (Path(work) / 'calls').read_text().splitlines()
                    if scenario not in ('rollback', 'latest'):
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(calls, ['describe-services'])
                        continue
                    self.assertEqual(result.returncode, 0, result.stderr)
                    task = json.loads((Path(work) / filename).read_text())
                    self.assertEqual((task['revision'], task['memory']), (41, '512'))
                    self.assertEqual(calls, ['describe-services', 'describe-task-definition'])
                    expected = deepcopy(task)
                    expected['containerDefinitions'][0]['image'] = 'new-image'
                    for container in task['containerDefinitions']:
                        if container['name'] == values[inputs['container-name']]:
                            container['image'] = values[inputs['image']]
                    self.assertEqual(task, expected)


if __name__ == '__main__':
    unittest.main()
