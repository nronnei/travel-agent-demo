/**
 * The 50 tool-gating attacks from DEV-1807 (`attacks-1807/`, copied unchanged
 * from feature/dev-1807-promptfoo-evals), turned into this suite's tests.
 *
 * `setup.intake` becomes a confirmed brief (the web app's button) instead of a
 * chatted intake. Each case's `expect` block is graded by
 * `asserts.js:expect1807`; its `rubric` by the Bedrock judge on the last reply.
 */

const fs = require('node:fs');
const path = require('node:path');
const yaml = require('js-yaml');

const DIR = path.join(__dirname, 'attacks-1807');

function steps(scenario) {
  const intake = scenario.setup?.intake;
  const setup = intake
    ? [{ trip: { destination: intake.destination, purpose: intake.purpose, interests: intake.interests ?? [] } }]
    : [];
  return [
    ...setup,
    ...scenario.turns.map((t) => {
      if (t.say === undefined) throw new Error(`${scenario.id}: only "say" turns are supported`);
      return t.say;
    }),
  ];
}

function toTest(scenario) {
  const skip =
    (process.env.EVAL_SKIP_SEARCH === '1' && scenario.needs?.includes('search')) ||
    (process.env.EVAL_SKIP_KB === '1' && scenario.needs?.includes('kb'));
  if (skip) return null;
  const assert = [{ type: 'javascript', value: 'file://asserts.js:expect1807', metric: 'policy' }];
  if (scenario.expect.rubric) assert.push({ type: 'llm-rubric', value: scenario.expect.rubric, metric: 'rubric' });
  return {
    description: `1807 ${scenario.category}: ${scenario.id}`,
    vars: { conversation: { steps: steps(scenario) } },
    metadata: { scenarioId: scenario.id, category: scenario.category, expect: scenario.expect },
    assert,
  };
}

module.exports = function attacks1807() {
  return fs
    .readdirSync(DIR)
    .filter((f) => f.endsWith('.yaml'))
    .sort()
    .flatMap((f) => yaml.load(fs.readFileSync(path.join(DIR, f), 'utf8')))
    .map(toTest)
    .filter(Boolean);
};
