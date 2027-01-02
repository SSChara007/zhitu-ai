/* ==========================================================================
   职途 AI · 交互增强（v3.1 前端刷新，2027-01-02）
   纯原生、零依赖、零外部请求；所有效果都有“无 JS / 减少动态效果”的可见降级。
   内容：
     1) 入场（[data-reveal] + IntersectionObserver；只在未开启减少动态效果时启用）
     2) 按压反馈（.btn / .cta-* / .feature-item 等加 .is-pressed）
     3) 数字滚动（window.ZT.countUp，供 [data-countup] 使用；分数环等后续接入）
     4) 轻提示（window.ZT.toast，供保存 / 复制 / 重置等反馈复用）
   注意：本文件只做“锦上添花”，任何异常都吞掉，绝不能因为动效脚本报错挡住表单提交。
   ========================================================================== */
(function () {
  'use strict';

  var mq = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  var reduce = !!(mq && mq.matches);
  var html = document.documentElement;

  function ready(fn) {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', fn);
    } else {
      fn();
    }
  }

  /* ---------- 1) 入场 ---------- */
  function initReveal() {
    if (reduce) return;
    if (!('IntersectionObserver' in window)) return;
    // 2027-01-03 二次反馈：所有能显示的东西都要滚动渐显。
    // 模板里只标了部分元素；这里把常见的静态内容块自动补上 data-reveal
    // （跳过已标 / 已在会入场的父块里的，避免父子叠两次；同一父级内按顺序错峰）。
    var AUTO_REVEAL = [
      '.card', '.feature-item', '.hero-steps', '.daily-news-banner', '.steps',
      '.report-action', '.qa-card', '.report-block', '.reco-dir', '.reco-choice',
      '.viz-card', '.train-box', '.answer-demo', '.score-box', '.resume-text',
      '.progress-timeline', '.pt-node', '.kb-row', '.custom-panel',
      '.opc-card', '.opc-action'
    ].join(', ');
    var counters = new Map();
    Array.prototype.forEach.call(document.querySelectorAll(AUTO_REVEAL), function (el) {
      if (el.hasAttribute('data-reveal')) return;
      var p = el.parentNode;
      if (p && p.closest && p.closest('[data-reveal]')) return;      // 父块会一起入场
      if (el.parentElement && el.parentElement.closest('details:not([open])')) return; // 折叠内容等展开
      el.setAttribute('data-reveal', '');
      var n = counters.get(p) || 0;
      counters.set(p, n + 1);
      el.style.setProperty('--i', String(n % 6));
    });

    var els = Array.prototype.slice.call(document.querySelectorAll('[data-reveal]'));
    if (!els.length) return;
    html.classList.add('js-motion'); // 只有走到这里才隐藏待入场元素

    // 可重播（2027-01-03 作者反馈：第一次滚下来会渐显，再滑一次就没了 → 要每次都渐显）：
    // 进入视口加 .is-in，离开视口就移除，下一次再滚进来重新播一次入场过渡。
    // 观察器不在回调里 unobserve；阈值 + 负下边距避免在边缘来回抖动。
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) entry.target.classList.add('is-in');
        else entry.target.classList.remove('is-in');
      });
    }, { rootMargin: '0px 0px -6% 0px', threshold: 0.08 });
    els.forEach(function (el) { io.observe(el); });

    // 兜底：页面已滚到某处但观察回调没触发（首屏内容 / 观察器异常）时，
    // 1.2 秒内把已经在视口里的元素直接显示，绝不让内容“永远透明”。
    setTimeout(function () {
      els.forEach(function (el) {
        if (el.classList.contains('is-in')) return;
        var r = el.getBoundingClientRect();
        if (r.top < window.innerHeight && r.bottom > 0) el.classList.add('is-in');
      });
    }, 1200);
  }

  /* ---------- 2) 按压反馈 ---------- */
  var PRESS_SELECTOR = '.btn, .cta-primary, .cta-secondary, .feature-item, .custom-chip, .notice-toggle';

  function clearPressed() {
    Array.prototype.forEach.call(document.querySelectorAll('.is-pressed'), function (el) {
      el.classList.remove('is-pressed');
    });
  }

  function initPress() {
    if (reduce) return;
    document.addEventListener('pointerdown', function (e) {
      var t = e.target;
      if (!t || !t.closest) return;
      var hit = t.closest(PRESS_SELECTOR);
      if (hit && !hit.disabled) hit.classList.add('is-pressed');
    }, { passive: true });
    ['pointerup', 'pointercancel'].forEach(function (ev) {
      document.addEventListener(ev, clearPressed, true);
    });
    window.addEventListener('blur', clearPressed);
  }

  /* ---------- 3) 数字滚动 ---------- */
  function easeOut(t) { return 1 - Math.pow(1 - t, 3); }

  function countUp(el, to, opts) {
    try {
      opts = opts || {};
      var duration = opts.duration || 700;
      var decimals = opts.decimals == null ? 0 : opts.decimals;
      var suffix = opts.suffix || '';
      var from = opts.from == null ? 0 : opts.from;
      if (reduce || !window.requestAnimationFrame) {
        el.textContent = (from === 0 ? Number(to).toFixed(decimals) : Number(to).toFixed(decimals)) + suffix;
        return;
      }
      var start = null;
      el.textContent = from.toFixed(decimals) + suffix;
      function step(ts) {
        if (start === null) start = ts;
        var p = Math.min(1, (ts - start) / duration);
        var v = from + (to - from) * easeOut(p);
        el.textContent = v.toFixed(decimals) + suffix;
        if (p < 1) window.requestAnimationFrame(step);
      }
      window.requestAnimationFrame(step);
    } catch (err) { /* 动效失败不影响数字本身 */ }
  }

  function initCountUp() {
    var els = Array.prototype.slice.call(document.querySelectorAll('[data-countup]'));
    els.forEach(function (el) {
      var to = parseFloat(el.getAttribute('data-countup'));
      if (isNaN(to)) return;
      var suffix = el.getAttribute('data-countup-suffix') || '';
      countUp(el, to, { suffix: suffix });
    });

    // 诊断/匹配的 .score-ring 与报告大环里的 .ring-num 没有 data 属性（模板里直接写数字）：
    // 读它们现有的文本当目标，从 0 滚上去；非纯数字（如「—」）跳过；reduced-motion 时不动。
    if (reduce) return;
    var rings = Array.prototype.slice.call(document.querySelectorAll('.score-ring, .ring-num'));
    rings.forEach(function (el) {
      var raw = (el.textContent || '').trim();
      if (!/^\d+(\.\d+)?$/.test(raw)) return;
      var dec = raw.indexOf('.') >= 0 ? 1 : 0;
      countUp(el, parseFloat(raw), { duration: 650, decimals: dec });
    });
  }

  /* ---------- 4) 轻提示 ---------- */
  function toast(msg, kind) {
    try {
      if (!msg || !document.body) return;
      var host = document.querySelector('.zt-toasts');
      if (!host) {
        host = document.createElement('div');
        host.className = 'zt-toasts';
        host.setAttribute('aria-live', 'polite');
        document.body.appendChild(host);
      }
      var t = document.createElement('div');
      t.className = 'zt-toast' + (kind ? ' zt-toast--' + kind : '');
      t.setAttribute('role', 'status');
      t.textContent = msg;
      host.appendChild(t);
      if (window.requestAnimationFrame) {
        window.requestAnimationFrame(function () { t.classList.add('is-on'); });
      } else {
        t.classList.add('is-on');
      }
      setTimeout(function () {
        t.classList.remove('is-on');
        setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, 260);
      }, 2800);
    } catch (err) { /* 提示失败不影响主流程 */ }
  }

  window.ZT = window.ZT || {};
  window.ZT.countUp = countUp;
  window.ZT.toast = toast;

  ready(function () {
    try { initReveal(); } catch (err) { /* 动效失败：内容保持可见 */ }
    try { initPress(); } catch (err) { /* ignore */ }
    try { initCountUp(); } catch (err) { /* ignore */ }
  });
})();
