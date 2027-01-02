/* 职途 AI · 活数据（2027-01-03，作者提议）
   让环 / 条 / 数字在「进入视口、鼠标悬停、键盘聚焦、手机点一下」时重新从 0 长出来。

   约定：
   - 触发块：带 data-live 的元素；块内的 .zt-ring / .zt-bar / .score-ring / .ring-num /
     [data-live-count] 都会被接管。
   - 数字：模板里写目标值（或 data-live-count 属性）；JS 只在动画期间改 textContent，
     播完恢复原始文本；没有 JS / 减少动态效果时什么都不做，页面显示最终值。
   - 环：模板写 inline --zt-p（0~100，pathLength=100）；CSS 基础态就是最终弧长。
   - 条：模板写 inline --w；CSS 基础态就是最终宽度。
   - 只做“显示”动画，不改变任何业务数据、不发起请求、不引入外部资源。 */
(function () {
  'use strict';
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (reduce) return;                                   // 减少动态效果：全部静态显示终值
  if (!('IntersectionObserver' in window)) return;
  if (!document || !document.querySelectorAll) return;

  var DUR = 900;                                        // 与 --zt-data-time 对齐
  var COUNT_SEL = '.score-ring, .ring-num, [data-live-count]';

  function qsa(sel, root) {
    return Array.prototype.slice.call(root.querySelectorAll(sel));
  }

  function fmt(v, dec) {
    return dec ? v.toFixed(dec) : String(Math.round(v));
  }

  function animateCount(c) {
    if (c.raf) cancelAnimationFrame(c.raf);
    var started = (window.performance && performance.now) ? performance.now() : Date.now();
    function now() { return (window.performance && performance.now) ? performance.now() : Date.now(); }
    function tick() {
      var p = Math.min(1, (now() - started) / DUR);
      var eased = 1 - Math.pow(1 - p, 3);               // easeOutCubic
      c.el.textContent = fmt(c.to * eased, c.dec);
      if (p < 1) c.raf = requestAnimationFrame(tick);
      else { c.el.textContent = c.raw; c.raf = 0; }
    }
    c.raf = requestAnimationFrame(tick);
  }

  function arm(block) {
    block.classList.remove('is-live');
    block.classList.add('is-armed');
    (block._ztCounts || []).forEach(function (c) {
      if (c.raf) { cancelAnimationFrame(c.raf); c.raf = 0; }
      c.el.textContent = fmt(0, c.dec);
    });
  }

  function play(block) {
    block.classList.remove('is-armed');
    block.classList.remove('is-live');
    void block.offsetWidth;                             // 强制回流：让条重新从 0 长
    block.classList.add('is-live');
    (block._ztCounts || []).forEach(animateCount);
  }

  function replay(block) {
    var t = Date.now();
    if (t - (block._ztLast || 0) < 420) return;         // 同一块 420ms 内不连播，避免抖动
    block._ztLast = t;
    arm(block);
    requestAnimationFrame(function () {
      requestAnimationFrame(function () { play(block); });
    });
  }

  var blocks = qsa('[data-live]', document);
  if (!blocks.length) return;

  blocks.forEach(function (block) {
    block._ztCounts = [];
    var accepted = qsa(COUNT_SEL, block);
    if (block.matches && block.matches(COUNT_SEL)) accepted.push(block);
    accepted.forEach(function (el) {
      if (el._ztTaken) return;
      el._ztTaken = true;
      var attr = el.getAttribute('data-live-count');
      var raw = (el.textContent || '').trim();
      var src = (attr !== null && attr !== '') ? attr : raw;
      if (!/^\d+(\.\d+)?$/.test(src)) return;
      block._ztCounts.push({
        el: el, raw: src, to: parseFloat(src),
        dec: src.indexOf('.') >= 0 ? 1 : 0, raf: 0
      });
    });
    arm(block);                                         // 先归零；进入视口时再播
  });

  // 进入视口播放；离开视口归零（滚回来会再播一次，与滚动渐显同节奏）
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      var el = entry.target;
      if (!entry.isIntersecting) { arm(el); return; }
      // 在会淡入的卡片里：等卡片淡入一会儿再播，别让用户错过前半段
      var delay = (el.closest && el.closest('[data-reveal]')) ? 240 : 0;
      if (delay) setTimeout(function () { play(el); }, delay);
      else if (Date.now() - (el._ztLast || 0) > 200) play(el);
    });
  }, { rootMargin: '0px 0px -8% 0px', threshold: 0.15 });
  blocks.forEach(function (b) { io.observe(b); });

  // 悬停 / 键盘聚焦 / 手机点按：重播该块（移出保持终值，不往回倒）
  blocks.forEach(function (b) {
    b.addEventListener('mouseenter', function () { replay(b); });
    b.addEventListener('focusin', function () { replay(b); });
    b.addEventListener('touchstart', function () { replay(b); }, { passive: true });
  });
})();
