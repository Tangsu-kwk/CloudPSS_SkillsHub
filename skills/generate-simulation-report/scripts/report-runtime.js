const fs = require('node:fs');
const path = require('node:path');

// 所有构建脚本共享同一份离线库版本和资源路径。
const PLOTLY_VERSION = '2.35.2';
const PLOTLY_MARKER = '<!-- REPORT_PLOTLY -->';
const PLOTLY_PATH = path.resolve(__dirname, `../assets/vendor/plotly-${PLOTLY_VERSION}.min.js`);

function assertEnvironment() {
  const majorVersion = Number(process.versions.node.split('.')[0]);
  if (!Number.isInteger(majorVersion) || majorVersion < 18) {
    throw new Error(`Node.js 18+ is required; found ${process.versions.node}.`);
  }
  if (!fs.existsSync(PLOTLY_PATH)) {
    throw new Error(`Local Plotly file was not found: ${PLOTLY_PATH}`);
  }

  const plotly = fs.readFileSync(PLOTLY_PATH, 'utf8');
  if (!plotly.includes(`plotly.js v${PLOTLY_VERSION}`)) {
    throw new Error(`Local Plotly version marker does not match ${PLOTLY_VERSION}.`);
  }
  return plotly;
}

function countOccurrences(text, value) {
  let count = 0;
  let index = 0;
  while ((index = text.indexOf(value, index)) !== -1) {
    count += 1;
    index += value.length;
  }
  return count;
}

module.exports = {
  PLOTLY_VERSION,
  PLOTLY_MARKER,
  PLOTLY_PATH,
  assertEnvironment,
  countOccurrences
};
