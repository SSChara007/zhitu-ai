/* 背景互动层：渐变之上的等值线 + 指针柔光。
   为什么单独成文件：现有 .zt-bg / .zt-grid / .zt-stars 三层保留不动，这一层只做
   “可有可无的景深”，关掉它（data-scene="off"）或浏览器不支持 canvas 时，
   页面仍应和原来完全一致。 */
(function () {
  'use strict';

  // 页面分级：对应 body 上的 data-scene="full|calm|off"。
  // off 直接退出——连 canvas 都不插入，省掉一块全屏合成层。
  var mode = (document.body && document.body.dataset.scene) || 'full';
  if (mode === 'off') return;

  // calm 用于报告/诊断这类需要读长文的页面：时间流速降到 1/3，偏折幅度减半，
  // 让背景“在场但不抢注意力”。
  var calm = mode === 'calm';

  // 用户开启「减弱动态效果」时不跑任何动画。这里保留 mq 本身，是为了响应
  // 系统设置在页面打开期间被切换（后面监听 change）。
  var mq = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  function isReduced() { return !!(mq && mq.matches); }

  var canvas = document.createElement('canvas');
  canvas.id = 'ztField';
  canvas.setAttribute('aria-hidden', 'true');
  // 内联样式而不是散到 style.css：这一层完全由本脚本管理，样式和画布一起删最省心。
  // z-index:-2 与 .zt-bg/.zt-grid 同层，靠 DOM 顺序压在渐变之上、网格与星点之下。
  canvas.style.cssText = 'position:fixed;inset:0;z-index:-2;pointer-events:none;display:block;';

  var ctx = canvas.getContext('2d');
  if (!ctx) return; // 极老浏览器/禁用 canvas：静默退出，不抛错，其余背景层照常。

  // 紧跟 .zt-bg 插入：同 z-index 下后者覆盖前者，正好形成“渐变 < 等值线 < 网格 < 星点”。
  var bg = document.querySelector('.zt-bg');
  if (bg && bg.parentNode) {
    bg.parentNode.insertBefore(canvas, bg.nextSibling);
  } else {
    document.body.insertBefore(canvas, document.body.firstChild);
  }

  var LINES = 40;      // 等值线条数
  var POINTS = 84;     // 每条线的采样点
  var W = 0;
  var H = 0;
  var dpr = 1;

  var t = 0;           // 流动相位（秒）
  var last = 0;        // 上一帧时间戳
  var rafId = 0;
  var interval = 1000 / 30;   // 30fps 封顶：全屏细线不需要 60fps，省电也更稳

  // 指针位置用归一化坐标（0~1），与画布尺寸解耦；px/py 是缓动后的实际值。
  var tx = 0.5;
  var ty = 0.5;
  var px = 0.5;
  var py = 0.5;

  // 自动降帧：连续 60 帧的绘制耗时均值 > 33ms 就退到 15fps，
  // 并关掉指针柔光与偏折——保住“还在流动”的最低成本，而不是整层消失。
  var degraded = false;
  var costSum = 0;
  var costFrames = 0;

  function resize() {
    W = window.innerWidth || 1;
    H = window.innerHeight || 1;
    // DPR 上限 1.5：高分屏上再乘 2 只是多画像素，视觉收益很小。
    dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    canvas.style.width = W + 'px';
    canvas.style.height = H + 'px';
    // 用 CSS 像素坐标绘制，DPR 缩放交给变换矩阵，采样点计算不用跟着放大。
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // 静态模式下没有下一帧兜底，尺寸变化后必须立刻重画一次。
    if (isReduced()) draw();
  }

  function draw() {
    if (!W || !H) return;
    ctx.clearRect(0, 0, W, H);

    // 指针柔光：青 → 紫 → 透明的宽半径光斑，作为等值线后面的底光。
    // 降级后不再绘制，因为全屏渐变填充正是最贵的一步。
    if (!degraded) {
      var gx = px * W;
      var gy = py * H;
      var radius = Math.max(W, H) * 0.34;
      var glow = ctx.createRadialGradient(gx, gy, 0, gx, gy, radius);
      glow.addColorStop(0, 'rgba(34,211,238,.075)');
      glow.addColorStop(0.5, 'rgba(124,92,255,.05)');
      glow.addColorStop(1, 'rgba(124,92,255,0)');
      ctx.fillStyle = glow;
      // 只刷光晕覆盖的那块方形区域（半径之外本来就是全透明）。
      // 之前对整屏 fillRect：1440×900@1.5 DPR ≈ 290 万像素 × 30fps，
      // 实测把帧率压到 26fps；收窄到指针周围后写入面积少了一个数量级。
      ctx.fillRect(gx - radius, gy - radius, radius * 2, radius * 2);
    }

    // calm 页面把指针偏折幅度减半；流动速度在帧循环里单独处理。
    var deflect = calm ? 22 : 44;

    for (var i = 0; i < LINES; i++) {
      var base = ((i + 0.5) / LINES) * H;
      // near 表示这条线离指针所在水平线多近：越近越亮、越粗，形成一层柔和的“聚光带”。
      var near = Math.max(0, 1 - Math.abs(base / H - py) * 3.0);
      var a = 0.026 + near * 0.085;
      // 每 3 条 1 条紫色，其余青色；保持原配色，只在透明度上做层次。
      ctx.strokeStyle = (i % 3 === 0)
        ? 'rgba(124,92,255,' + (a * 0.9).toFixed(4) + ')'
        : 'rgba(34,211,238,' + a.toFixed(4) + ')';
      ctx.lineWidth = 1 + near * 0.4;
      ctx.beginPath();
      for (var j = 0; j < POINTS; j++) {
        var nx = j / (POINTS - 1);
        var wave = Math.sin(nx * 4.6 + i * 0.21 + t * 1.7) * 15 +
                   Math.sin(nx * 1.7 - i * 0.12 + t * 0.9) * 34;
        if (!degraded) {
          // 归一化距离：半径约 0.69 个画布单位，指针附近才有偏折，远处保持原波形。
          var dx = nx - px;
          var dy = base / H - py;
          var dist = Math.sqrt(dx * dx + dy * dy);
          var pull = Math.max(0, 1 - dist * 1.45);
          wave += pull * pull * deflect * Math.sin(nx * 9 + t * 2.6 + i * 0.35);
        }
        var x = nx * W;
        var y = base + wave;
        if (j === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
  }

  function trackCost(cost) {
    if (degraded) return;
    costSum += cost;
    costFrames++;
    if (costFrames < 60) return;
    var avg = costSum / costFrames;
    costSum = 0;
    costFrames = 0;
    if (avg > 33) {
      degraded = true;
      interval = 1000 / 15; // 降帧
      window.removeEventListener('mousemove', onMove); // 停掉指针相关计算
    }
  }

  function frame(now) {
    rafId = requestAnimationFrame(frame);
    if (!last) last = now;
    var delta = now - last;
    // 30fps 封顶：没到间隔就等下一帧；last 不推进，时间不会丢。
    if (delta < interval) return;
    last = now;

    // 切后台回来时 delta 可能非常大，钳到 100ms，避免相位一帧跳太远。
    var dt = Math.min(delta, 100) / 1000;
    // 流速：常规 0.5、阅读页 0.16，再快就会显得吵。
    t += dt * (calm ? 0.16 : 0.5);

    // 0.055 的逐帧缓动：鼠标快速划动时线不会硬跟，柔光也不抖。
    if (!degraded) {
      px += (tx - px) * 0.055;
      py += (ty - py) * 0.055;
    }

    var started = performance.now();
    draw();
    trackCost(performance.now() - started);
  }

  function onMove(e) {
    // 只监听 window 上的 mousemove，不往具体元素上挂，页面结构变化时也不会失效。
    tx = Math.min(1, Math.max(0, e.clientX / (W || 1)));
    ty = Math.min(1, Math.max(0, e.clientY / (H || 1)));
  }

  function stop() {
    if (rafId) cancelAnimationFrame(rafId);
    rafId = 0;
    window.removeEventListener('mousemove', onMove);
  }

  function start() {
    stop(); // 防止变化监听器重复触发时叠出两条 rAF 链
    if (isReduced()) {
      // 减弱动态：只画一帧静态画面，不启动 rAF、不监听指针。
      px = tx;
      py = ty;
      draw();
      return;
    }
    if (!degraded) window.addEventListener('mousemove', onMove, { passive: true });
    last = 0;
    rafId = requestAnimationFrame(frame);
  }

  window.addEventListener('resize', resize);
  if (mq) {
    // 页面打开期间用户切换系统设置也要立刻生效：开 → 定格；关 → 恢复动画。
    if (mq.addEventListener) mq.addEventListener('change', start);
    else if (mq.addListener) mq.addListener(start);
  }

  resize();
  start();
})();
