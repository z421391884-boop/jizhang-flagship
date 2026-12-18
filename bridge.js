/* 记账旗舰版 3.0 本地桥：自动保存、导航、工具函数 */
(function () {
  'use strict';
  if (window.__JZQJB_BRIDGE__) return;
  window.__JZQJB_BRIDGE__ = true;

  var proto = Storage.prototype;
  var nativeSet = proto.setItem;
  var nativeRemove = proto.removeItem;
  var nativeClear = proto.clear;

  var dirty = false;
  var timer = null;
  var flushing = false;
  var pending = false;
  var lastStatus = 0;
  var lastTs = Number(localStorage.getItem('__sync_ts') || 0);

  function nextTs() {
    lastTs = Math.max(Date.now(), lastTs + 1);
    return lastTs;
  }

  function api() {
    try { return window.pywebview && window.pywebview.api; } catch (e) { return null; }
  }

  function snapshot() {
    var out = {};
    try {
      for (var i = 0; i < localStorage.length; i++) {
        var key = localStorage.key(i);
        if (!key || key === '__sync_ts' || key === LEDGER_KEY) continue;
        var val = localStorage.getItem(key);
        if (val !== null) out[key] = val;
      }
    } catch (e) { /* ignore */ }
    return out;
  }

  function setStatus(text, ok, sticky) {
    try {
      var el = document.getElementById('__syncStatus');
      if (!el) {
        el = document.createElement('div');
        el.id = '__syncStatus';
        el.style.cssText = [
          'position:fixed', 'left:10px', 'bottom:10px', 'z-index:2147483000',
          'padding:4px 9px', 'border-radius:10px', 'font-size:11px',
          'font-family:system-ui,sans-serif', 'pointer-events:none',
          'transition:opacity .25s', 'opacity:0', 'background:#10b981', 'color:#fff',
          'box-shadow:0 2px 8px rgba(0,0,0,.15)'
        ].join(';');
        (document.body || document.documentElement).appendChild(el);
      }
      el.textContent = text;
      el.style.background = ok ? '#10b981' : '#ef4444';
      el.style.opacity = '1';
      lastStatus = Date.now();
      clearTimeout(el.__timer);
      if (!sticky) {
        el.__timer = setTimeout(function () { el.style.opacity = '0'; }, 1200);
      }
    } catch (e) { /* ignore */ }
  }

  function schedule(delay) {
    if (timer) clearTimeout(timer);
    timer = setTimeout(function () { timer = null; flush(false); }, delay || 160);
  }

  function markDirty() {
    dirty = true;
    try {
      // 直接调用原生 setItem，避免递归
      nativeSet.call(localStorage, '__sync_ts', String(nextTs()));
    } catch (e) { /* ignore */ }
    schedule();
  }

  async function flush(force) {
    if (!api()) { pending = true; return false; }
    if (!dirty && !pending) return true;
    if (flushing) { pending = true; return false; }
    flushing = true;
    var snap = snapshot();
    var ts = nextTs();
    try { nativeSet.call(localStorage, '__sync_ts', String(ts)); } catch (e) {}
    try {
      var res = await api().save_store(JSON.stringify(snap), ts);
      if (res && res.ok) {
        dirty = false;
        pending = false;
        if (res.skipped) {
          setStatus('已保存（本页较旧，已保留新数据）', true, false);
        } else {
          setStatus('已保存到本地文件夹', true, false);
        }
        return true;
      }
      setStatus('保存失败：' + ((res && res.error) || '未知错误'), false, true);
      return false;
    } catch (e) {
      setStatus('保存失败：' + (e && e.message ? e.message : e), false, true);
      return false;
    } finally {
      flushing = false;
      if (pending) { pending = false; schedule(300); }
    }
  }

  var LEDGER_KEY = 'accountingLedgers';
  var ledgerDirty = false;
  var ledgerTimer = null;
  var ledgerFlushing = false;
  var ledgerWaiters = [];

  // 账本主数据不走 localStorage（避免 5–10MB 配额），由 Python 直接写入本地 data.json
  window.readLedgers = function () {
    try {
      if (window.__LEDGERS_OBJ__ && typeof window.__LEDGERS_OBJ__ === 'object') return window.__LEDGERS_OBJ__;
      var raw = (typeof window.__LEDGERS_JSON__ === 'string' && window.__LEDGERS_JSON__) ? window.__LEDGERS_JSON__ : '{"总账单":[]}';
      var obj = JSON.parse(raw);
      if (!obj || typeof obj !== 'object' || Array.isArray(obj)) obj = { '总账单': [] };
      if (!obj['总账单']) obj['总账单'] = [];
      window.__LEDGERS_OBJ__ = obj;
      return obj;
    } catch (e) { return { '总账单': [] }; }
  };

  window.writeLedgers = function (obj) {
    if (obj && typeof obj === 'object') window.__LEDGERS_OBJ__ = obj;
    ledgerDirty = true;
    if (ledgerTimer) clearTimeout(ledgerTimer);
    ledgerTimer = setTimeout(function () { ledgerTimer = null; window.flushLedgers(false); }, 220);
  };

  window.flushLedgers = async function (force) {
    var a = api();
    if (!a || !a.save_ledgers) return false;
    if (!ledgerDirty && !force) return true;
    if (ledgerFlushing) {
      if (ledgerTimer) { clearTimeout(ledgerTimer); ledgerTimer = null; }
      return new Promise(function (resolve) { ledgerWaiters.push(resolve); });
    }
    ledgerFlushing = true;
    try {
      var obj = window.__LEDGERS_OBJ__ || window.readLedgers();
      var json = JSON.stringify(obj);
      var ts = nextTs();
      try { nativeSet.call(localStorage, '__sync_ts', String(ts)); } catch (e) {}
      var res = await a.save_ledgers(json, ts);
      if (res && res.ok) {
        ledgerDirty = false;
        setStatus('账本已保存到本地文件', true, false);
        return true;
      }
      setStatus('账本保存失败：' + ((res && res.error) || '未知错误'), false, true);
      return false;
    } catch (e) {
      setStatus('账本保存失败：' + (e && e.message ? e.message : e), false, true);
      return false;
    } finally {
      ledgerFlushing = false;
      if (ledgerDirty) {
        if (ledgerTimer) clearTimeout(ledgerTimer);
        ledgerTimer = setTimeout(function () { ledgerTimer = null; window.flushLedgers(false); }, 300);
      }
      var waiters = ledgerWaiters; ledgerWaiters = [];
      waiters.forEach(function (cb) {
        try {
          if (ledgerDirty || force) window.flushLedgers(false).then(cb);
          else cb(true);
        } catch (e) { cb(false); }
      });
    }
  };

  window.__snapshotStore = snapshot;
  window.__flushStore = flush;
  window.__ledgerState = function () { return { dirty: ledgerDirty, flushing: ledgerFlushing }; };

  function safeParse(value, fallback) {
    if (value === null || value === undefined || value === '') return fallback;
    try {
      var parsed = JSON.parse(value);
      return parsed === null || parsed === undefined ? fallback : parsed;
    } catch (e) { return fallback; }
  }

  function esc(value) {
    if (value === null || value === undefined) return '';
    return String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function pad(n) { return String(n).padStart(2, '0'); }

  function localDateStr(d) {
    d = d || new Date();
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  }

  function localDateTimeStr(d) {
    d = d || new Date();
    return localDateStr(d) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  function daysInMonth(year, month) {
    return new Date(Number(year), Number(month), 0).getDate();
  }

  function num(value, fallback) {
    var n = Number(value);
    return isFinite(n) ? n : (fallback === undefined ? 0 : fallback);
  }

  function uuid() {
    try {
      if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    } catch (e) { /* ignore */ }
    return 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
  }

  window.safeParse = safeParse;
  window.esc = esc;
  window.escapeHtml = esc;
  window.localDateStr = localDateStr;
  window.localDateTimeStr = localDateTimeStr;
  window.daysInMonth = daysInMonth;
  window.toNumber = num;
  window.uuid = uuid;

  window.applyStore = function (data, ts) {
    try {
      var keep = {};
      Object.keys(data || {}).forEach(function (k) { keep[k] = true; });
      for (var i = localStorage.length - 1; i >= 0; i--) {
        var key = localStorage.key(i);
        if (key && key !== '__sync_ts' && !keep[key]) nativeRemove.call(localStorage, key);
      }
      Object.keys(data || {}).forEach(function (k) {
        if (k === LEDGER_KEY) {
          try {
            var raw = String(data[k] || '{"总账单":[]}');
            var obj = JSON.parse(raw);
            if (!obj || typeof obj !== 'object' || Array.isArray(obj)) obj = { '总账单': [] };
            window.__LEDGERS_OBJ__ = obj;
            ledgerDirty = true;
            if (window.flushLedgers) setTimeout(function () { window.flushLedgers(true); }, 0);
          } catch (e) { /* ignore */ }
          return;
        }
        nativeSet.call(localStorage, k, String(data[k]));
      });
      nativeSet.call(localStorage, '__sync_ts', String(ts || Date.now()));
      lastTs = Number(ts || Date.now());
      dirty = false;
    } catch (e) { /* ignore */ }
  };

  window.saveDataUrl = async function (dataUrl, kind) {
    if (!api() || !dataUrl) return null;
    try {
      var m = /^data:image\/([a-zA-Z0-9.+-]+);base64,/.exec(dataUrl);
      var ext = m ? '.' + (m[1] === 'jpeg' ? 'jpg' : m[1]) : '';
      var res = await api().save_asset(dataUrl, kind || 'image', ext);
      return res && res.ok ? res.url : null;
    } catch (e) { return null; }
  };

  window.goPage = function (page) {
    var go = function () { window.location.href = page; };
    try {
      var led = window.flushLedgers ? window.flushLedgers(true) : Promise.resolve(true);
      Promise.race([led, new Promise(function (resolve) { setTimeout(resolve, 3000); })])
        .catch(function () {})
        .then(function () {
          try {
            return Promise.race([
              flush(true),
              new Promise(function (resolve) { setTimeout(resolve, 500); })
            ]);
          } catch (e) { return true; }
        })
        .catch(function () {})
        .finally(go);
    } catch (e) { go(); }
  };

  window.goBack = function () {
    try {
      if (window.history.length > 1) window.history.back();
      else window.goPage('index.html');
    } catch (e) { window.goPage('index.html'); }
  };

  // 拦截 localStorage 写入（只针对 localStorage，不影响 sessionStorage）
  proto.setItem = function (key, value) {
    var result = nativeSet.call(this, key, value);
    if (this === window.localStorage) markDirty();
    return result;
  };
  proto.removeItem = function (key) {
    var result = nativeRemove.call(this, key);
    if (this === window.localStorage) markDirty();
    return result;
  };
  proto.clear = function () {
    var result = nativeClear.call(this);
    if (this === window.localStorage) markDirty();
    return result;
  };

  window.addEventListener('pywebviewready', function () {
    var localTs = Number(localStorage.getItem('__sync_ts') || 0);
    var remoteTs = Number(window.__REMOTE_TS__ || 0);
    lastTs = Math.max(lastTs, localTs, remoteTs);
    // 启动时以 Python 数据文件为准，避免旧浏览器缓存覆盖较新的本地数据。
    if (dirty) schedule(60);
    else setStatus('本地数据已加载', true, false);
  });

  window.addEventListener('pagehide', function () { try { window.flushLedgers(true); } catch (e) {} flush(true); });
  window.addEventListener('beforeunload', function () { try { window.flushLedgers(true); } catch (e) {} flush(true); });
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') {
      try { window.flushLedgers(true); } catch (e) {}
      flush(true);
    }
  });

  // 兜底：每 30 秒检查一次未保存内容
  setInterval(function () { if (dirty && !flushing) flush(false); if (ledgerDirty && !ledgerFlushing) window.flushLedgers(false); }, 30000);
})();
