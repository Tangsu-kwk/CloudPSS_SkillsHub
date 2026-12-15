#!/usr/bin/env node

const fs = require('node:fs');
const path = require('node:path');
const {
  PLOTLY_MARKER,
  assertEnvironment,
  countOccurrences
} = require('./report-runtime');
const { CHART_SPECS_ID, buildRendererPayload, collectScriptBlocks, validateChartContract } = require('./report-chart-contract');

function buildOfflinePayload(plotly) {
  // 直接按标记位置拼接，避免 String.replace 将 Plotly 源码中的 $& 等字符当作替换语法。
  return `<script id="report-plotly-library">\n${plotly}\n</script>\n${buildRendererPayload()}`;
}

function validateSource(source) {
  const issues = [];
  if (countOccurrences(source, PLOTLY_MARKER) !== 1) {
    issues.push('Source must contain exactly one REPORT_PLOTLY marker.');
  }
  if (/<script\b[^>]*\bsrc\s*=\s*["'][^"']*plotly[^"']*["']/i.test(source)) {
    issues.push('Source must not contain a Plotly script src tag.');
  }
  if (/plotly\.js v2\.35\.2/i.test(source)) {
    issues.push('Source must not contain embedded Plotly library code.');
  }
  if (/id\s*=\s*["']report-plotly-library["']/i.test(source)) {
    issues.push('Source must not contain the assembled Plotly library block.');
  }
  if (/Plotly\.(?:newPlot|react)\s*\(/i.test(source)) {
    issues.push('Source must not contain Plotly render calls; use report-chart-specs JSON.');
  }
  const htmlEndMatch = /<\/html\s*>/i.exec(source);
  if (htmlEndMatch && source.slice(htmlEndMatch.index + htmlEndMatch[0].length).trim() !== '') {
    issues.push('Source must not contain content after the HTML root closes.');
  }
  const contract = validateChartContract(source, new Set([CHART_SPECS_ID]));
  issues.push(...contract.issues);
  const sourceScripts = collectScriptBlocks(source);
  if (sourceScripts.some((block) => block.attributes && !/\bid\s*=\s*["']report-chart-specs["']/i.test(block.attributes))) {
    issues.push('Source must not contain executable script blocks.');
  }
  if (issues.length > 0) throw new Error(issues.join(' '));
}

try {
  const argumentsList = process.argv.slice(2);
  if (argumentsList.length !== 2) {
    throw new Error('Usage: node build-report.js <report.source.html> <report.html>');
  }
  const [inputPath, outputPath] = argumentsList;
  const plotly = assertEnvironment();
  const resolvedInput = path.resolve(inputPath);
  const resolvedOutput = path.resolve(outputPath);
  if (!fs.existsSync(resolvedInput)) throw new Error(`Source HTML file was not found: ${resolvedInput}`);

  const source = fs.readFileSync(resolvedInput, 'utf8');
  validateSource(source);
  const markerIndex = source.indexOf(PLOTLY_MARKER);
  const payload = buildOfflinePayload(plotly);
  const report = source.slice(0, markerIndex) + payload + source.slice(markerIndex + PLOTLY_MARKER.length);

  // 原子写入保证构建失败时不会覆盖已有的可交付报告。
  fs.mkdirSync(path.dirname(resolvedOutput), { recursive: true });
  const temporaryOutput = `${resolvedOutput}.tmp-${process.pid}`;
  fs.writeFileSync(temporaryOutput, report, 'utf8');
  fs.renameSync(temporaryOutput, resolvedOutput);
  console.log(`Built offline report: ${resolvedOutput}`);
} catch (error) {
  console.error(`ERROR: ${error.message}`);
  process.exitCode = 1;
}
