'use strict';
/* 背景互动层冒烟测试：在 Node 里真正执行 static/js/scene.js。
 * 原来的测试只 grep 源码关键字，JS 运行时直接抛错也能过；这里用手写的最小
 * DOM/canvas 桩跑起来，只断言用户可观察的结果：有没有 canvas、有没有启动 rAF。
 * 只用 Node 内置模块（fs/vm/path），不引任何 npm 依赖。
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SCENE_JS = path.join(__dirname, '..', '..', 'static', 'js', 'scene.js');
const source = fs.readFileSync(SCENE_JS, 'utf8');

function runScene(mode, reduced) {
  const seen = { canvases: 0, rafCalls: 0 };
  const gradient = { addColorStop() {} };
  const ctx = {
    setTransform() {}, clearRect() {}, fillRect() {}, beginPath() {},
    moveTo() {}, lineTo() {}, stroke() {}, createRadialGradient() { return gradient; },
  };
  const canvas = { style: {}, setAttribute() {}, getContext() { return ctx; } };
  const body = { dataset: { scene: mode }, insertBefore() {} };
  const documentStub = {
    body,
    createElement(tag) { if (tag === 'canvas') seen.canvases += 1; return canvas; },
    querySelector() { return null; },
  };
  const windowStub = {
    innerWidth: 1024, innerHeight: 768, devicePixelRatio: 1,
    addEventListener() {}, removeEventListener() {},
    matchMedia() { return { matches: reduced, addEventListener() {}, addListener() {} }; },
  };
  const sandbox = {
    window: windowStub, document: documentStub, Math,
    performance: { now() { return 0; } },
    requestAnimationFrame() { seen.rafCalls += 1; return seen.rafCalls; },
    cancelAnimationFrame() {},
  };
  vm.runInNewContext(source, sandbox, { filename: SCENE_JS });
  return seen;
}

const cases = [
  ['data-scene="off" 不创建 canvas、不启动 rAF',
    () => runScene('off', false), (s) => s.canvases === 0 && s.rafCalls === 0],
  ['prefers-reduced-motion: reduce 创建 canvas 但不启动 rAF',
    () => runScene('full', true), (s) => s.canvases === 1 && s.rafCalls === 0],
  ['正常模式创建 canvas 并启动 rAF',
    () => runScene('full', false), (s) => s.canvases === 1 && s.rafCalls >= 1],
];

let failed = false;
for (const [name, run, check] of cases) {
  try {
    const seen = run();
    if (check(seen)) {
      console.log(`ok: ${name}`);
    } else {
      failed = true;
      console.error(`FAIL: ${name} (canvas=${seen.canvases}, raf=${seen.rafCalls})`);
    }
  } catch (err) {
    failed = true;
    console.error(`FAIL: ${name} 执行抛错: ${err && err.stack ? err.stack : err}`);
  }
}
if (failed) process.exit(1);
console.log('scene smoke: 3/3 passed');
