#!/usr/bin/env node

const fs = require('node:fs');
const assert = require('node:assert/strict');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const skillRoot = path.resolve(__dirname, '..');
const scripts = path.join(skillRoot, 'scripts');
const fixtures = path.join(__dirname, 'fixtures');
const outputDir = fs.mkdtempSync(path.join(os.tmpdir(), 'simulation-report-skill-'));

function run(args, expectedStatus) {
  const result = spawnSync(process.execPath, args, { cwd: skillRoot, encoding: 'utf8' });
  if (result.status !== expectedStatus) {
    throw new Error(`Expected exit ${expectedStatus}, received ${result.status}: ${args.join(' ')}\n${result.stdout}\n${result.stderr}`);
  }
  return result;
}

// 直接构建离线报告；源文件违规与正文乱码必须被阻止。
const source = path.join(fixtures, 'minimal.source.html');
const offlineReport = path.join(outputDir, 'offline.html');
run([path.join(scripts, 'check-environment.js')], 0);
run([path.join(scripts, 'build-report.js'), source, offlineReport], 0);
run([path.join(scripts, 'check-report.js'), offlineReport], 0);
run([path.join(scripts, 'build-report.js'), path.join(fixtures, 'duplicate-marker.source.html'), path.join(outputDir, 'duplicate.html')], 1);
run([path.join(scripts, 'build-report.js'), path.join(fixtures, 'plotly-src.source.html'), path.join(outputDir, 'src.html')], 1);
run([path.join(scripts, 'build-report.js'), path.join(fixtures, 'bare-plotly.source.html'), path.join(outputDir, 'bare-plotly.html')], 1);
run([path.join(scripts, 'build-report.js'), path.join(fixtures, 'unmatched-chart.source.html'), path.join(outputDir, 'unmatched-chart.html')], 1);
run([path.join(scripts, 'build-report.js'), path.join(fixtures, 'content-after-html.source.html'), path.join(outputDir, 'content-after-html.html')], 1);
run([path.join(scripts, 'build-report.js'), path.join(fixtures, 'replacement-character.source.html'), path.join(outputDir, 'encoding.html')], 0);
run([path.join(scripts, 'check-report.js'), path.join(outputDir, 'encoding.html')], 1);

// 最终报告被改成外部加载或内嵌库被篡改时，离线质检必须失败。
const report = fs.readFileSync(offlineReport, 'utf8');
const externalReport = path.join(outputDir, 'external.html');
fs.writeFileSync(externalReport, report.replace('<script id="report-plotly-library">', '<script id="report-plotly-library" src="https://example.invalid/plotly.js">'));
const externalCheck = run([path.join(scripts, 'check-report.js'), externalReport], 1);
assert.match(externalCheck.stderr, /must not contain external script sources/);
const tamperedReport = path.join(outputDir, 'tampered.html');
fs.writeFileSync(tamperedReport, report.replace('plotly.js v2.35.2', 'plotly.js modified'));
const tamperedCheck = run([path.join(scripts, 'check-report.js'), tamperedReport], 1);
assert.match(tamperedCheck.stderr, /does not exactly match the vendor file/);

// 事件属性不得绕过源文件和最终报告检查。
const eventHandler = ' onload="var s=document.createElement(\'script\');s.src=\'https://example.invalid/library.js\';document.head.appendChild(s)"';
const eventSource = path.join(outputDir, 'event.source.html');
fs.writeFileSync(eventSource, fs.readFileSync(source, 'utf8').replace('<body>', `<body${eventHandler}>`));
const eventBuild = run([path.join(scripts, 'build-report.js'), eventSource, path.join(outputDir, 'event-built.html')], 1);
assert.match(eventBuild.stderr, /event handler/i);
const eventReport = path.join(outputDir, 'event.html');
fs.writeFileSync(eventReport, report.replace('<body>', `<body${eventHandler}>`));
const eventCheck = run([path.join(scripts, 'check-report.js'), eventReport], 1);
assert.match(eventCheck.stderr, /event handler/i);

// 渲染器必须完整匹配，不能在保留 newPlot 调用的同时加入动态 import。
const modifiedRenderer = path.join(outputDir, 'renderer.html');
fs.writeFileSync(modifiedRenderer, report.replace('window.Plotly.newPlot(chart,', 'import("https://example.invalid/library.js");window.Plotly.newPlot(chart,'));
const rendererCheck = run([path.join(scripts, 'check-report.js'), modifiedRenderer], 1);
assert.match(rendererCheck.stderr, /fixed Plotly renderer/i);

// 无引号 src 也必须识别为外部脚本。
const unquotedReport = path.join(outputDir, 'unquoted.html');
fs.writeFileSync(unquotedReport, report.replace('<script id="report-plotly-library">', '<script id="report-plotly-library" src=https://example.invalid/library.js>'));
const unquotedCheck = run([path.join(scripts, 'check-report.js'), unquotedReport], 1);
assert.match(unquotedCheck.stderr, /must not contain external script sources/);
console.log('Regression checks passed.');
