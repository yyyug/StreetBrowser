'use strict';
/* 沉浸模式：環境聲景 + 空間音效 + 腳步 + TTS 導覽 + 時間天氣。
   全部 Web Audio 合成，唔用外部音檔；天氣用天文台開放數據，失敗靜默。 */
(function () {
  var btn = document.createElement('button');
  btn.type = 'button';
  btn.id = 'immersive-toggle';
  btn.textContent = '沉浸模式';
  btn.setAttribute('aria-pressed', 'false');
  btn.setAttribute('aria-label', '沉浸模式，聲音導覽開關');
  var status = document.createElement('p');
  status.id = 'immersive-status';
  status.setAttribute('aria-live', 'polite');
  var h1 = document.querySelector('h1');
  if (h1 && h1.parentNode) {
    h1.parentNode.insertBefore(btn, h1.nextSibling);
    h1.parentNode.insertBefore(status, btn.nextSibling);
  } else {
    document.body.insertBefore(status, document.body.firstChild);
    document.body.insertBefore(btn, status);
  }

  var ctx = null, master = null, nodes = [], timers = [], on = false, walkGen = 0;

  function streetName() { return h1 ? h1.textContent : ''; }
  function sceneType() {
    var n = streetName(), body = document.body.textContent;
    if (/公園|花園|休憩|遊樂場/.test(n)) return 'park';
    if (/海旁|海濱|海邊|灣|濱|碼頭|海堤/.test(n)) return 'sea';
    if (/公路|幹線|快速|繞道|大道|幹道/.test(n)) return 'main';
    if (/道$|道（|大街|大馬路/.test(n)) return 'main';
    if (/里$|巷$|坊$|村/.test(n)) return 'quiet';
    if ((body.match(/巴士站/g) || []).length >= 4) return 'main';
    return 'quiet';
  }
  function noiseBuffer() {
    var len = ctx.sampleRate * 2, buf = ctx.createBuffer(1, len, ctx.sampleRate);
    var d = buf.getChannelData(0), last = 0;
    for (var i = 0; i < len; i++) { var w = Math.random() * 2 - 1; last = (last + 0.02 * w) / 1.02; d[i] = last * 3.5; }
    return buf;
  }
  function whiteBuffer() {
    var len = ctx.sampleRate * 2, buf = ctx.createBuffer(1, len, ctx.sampleRate);
    var d = buf.getChannelData(0);
    for (var i = 0; i < len; i++) d[i] = Math.random() * 2 - 1;
    return buf;
  }
  function loopNoise(buf, filterType, freq, gainVal, pan) {
    var src = ctx.createBufferSource(); src.buffer = buf; src.loop = true;
    var f = ctx.createBiquadFilter(); f.type = filterType; f.frequency.value = freq;
    var g = ctx.createGain(); g.gain.value = gainVal;
    src.connect(f); f.connect(g);
    if (pan !== undefined && ctx.createStereoPanner) {
      var p = ctx.createStereoPanner(); p.pan.value = pan; g.connect(p); p.connect(master);
    } else g.connect(master);
    src.start(); nodes.push(src);
    return g;
  }
  function every(ms, fn) { var t = setInterval(fn, ms); timers.push(t); return t; }
  function later(ms, fn) { var t = setTimeout(fn, ms); timers.push(t); return t; }

  /* 1. 環境聲景 */
  function ambience(type) {
    var brown = noiseBuffer(), white = whiteBuffer();
    if (type === 'main') {
      loopNoise(brown, 'lowpass', 500, 0.16);            // 車流底噪
      every(3500, function () { if (on && Math.random() < 0.8) carPass(); });
    } else if (type === 'sea') {
      var g = loopNoise(white, 'lowpass', 900, 0.05);    // 海浪
      var lfo = ctx.createOscillator(); lfo.frequency.value = 0.09;
      var lg = ctx.createGain(); lg.gain.value = 0.035;
      lfo.connect(lg); lg.connect(g.gain); lfo.start(); nodes.push(lfo);
    } else if (type === 'park') {
      loopNoise(brown, 'lowpass', 300, 0.03);
      every(1800, function () { if (on && Math.random() < 0.75) bird(); });
    } else {
      loopNoise(brown, 'lowpass', 350, 0.035);           // 住宅靜
      every(9000, function () { if (on && Math.random() < 0.4) carPass(0.04); });
    }
  }
  function carPass(vol) {
    var src = ctx.createBufferSource(); src.buffer = whiteBuffer();
    var f = ctx.createBiquadFilter(); f.type = 'bandpass'; f.Q.value = 1.2;
    var g = ctx.createGain(); var t = ctx.currentTime;
    f.frequency.setValueAtTime(400, t);
    f.frequency.exponentialRampToValueAtTime(1200, t + 1.2);
    f.frequency.exponentialRampToValueAtTime(350, t + 2.6);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(vol || 0.12, t + 1.2);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 2.6);
    src.connect(f); f.connect(g);
    if (ctx.createStereoPanner) {
      var p = ctx.createStereoPanner();
      p.pan.setValueAtTime(-0.9, t); p.pan.linearRampToValueAtTime(0.9, t + 2.6);
      g.connect(p); p.connect(master);
    } else g.connect(master);
    src.start(); src.stop(t + 2.7);
  }
  function bird() {
    var o = ctx.createOscillator(), g = ctx.createGain(), t = ctx.currentTime;
    var base = 2400 + Math.random() * 1600;
    o.frequency.setValueAtTime(base, t);
    o.frequency.exponentialRampToValueAtTime(base * 1.35, t + 0.08);
    o.frequency.exponentialRampToValueAtTime(base * 0.9, t + 0.16);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(0.045, t + 0.03);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.2);
    o.connect(g);
    if (ctx.createStereoPanner) {
      var p = ctx.createStereoPanner(); p.pan.value = Math.random() * 1.6 - 0.8;
      g.connect(p); p.connect(master);
    } else g.connect(master);
    o.start(); o.stop(t + 0.22);
  }

  /* 5. 時間天氣 */
  function timeWeather() {
    var hour = new Date().getHours();
    if (hour >= 19 || hour < 6) {                        // 夜晚蟲聲
      every(700, function () {
        if (!on || Math.random() < 0.35) return;
        var o = ctx.createOscillator(), g = ctx.createGain(), t = ctx.currentTime;
        o.frequency.value = 4200 + Math.random() * 600;
        g.gain.setValueAtTime(0.0001, t);
        g.gain.exponentialRampToValueAtTime(0.018, t + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t + 0.09);
        o.connect(g); g.connect(master); o.start(); o.stop(t + 0.1);
      });
    }
    fetch('https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=rhrread&lang=tc')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!on) return;
        var rain = 0, list = (d.rainfall && d.rainfall.data) || [];
        list.forEach(function (x) { rain = Math.max(rain, x.max || 0); });
        if (rain > 0) loopNoise(whiteBuffer(), 'highpass', 1200, 0.05);  // 雨聲
      })
      .catch(function () { /* API 失敗靜默 */ });
  }

  /* 2. 空間音效 */
  function panOut(node, pan) {
    if (ctx.createStereoPanner) {
      var p = ctx.createStereoPanner(); p.pan.value = pan;
      node.connect(p); p.connect(master);
    } else node.connect(master);
  }
  function tone(freq, dur, pan, vol, type, delay) {
    var o = ctx.createOscillator(), g = ctx.createGain();
    var t = ctx.currentTime + (delay || 0);
    o.type = type || 'sine'; o.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(vol || 0.08, t + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g); panOut(g, pan); o.start(t); o.stop(t + dur + 0.05);
  }
  function itemSound(item) {
    var pan = item.side === '左邊' ? -0.8 : 0.8, text = item.text;
    if (/巴士站/.test(text)) { tone(180, 0.7, pan, 0.14, 'sawtooth'); tone(880, 0.15, pan, 0.06, 'sine', 0.5); }
    else if (/過路處|過馬路|行人過路/.test(text)) {
      for (var i = 0; i < 5; i++) tone(1500, 0.05, pan, 0.05, 'square', i * 0.18);  // 行人燈滴答
    } else if (/港鐵|地鐵|站.*出口|出入口/.test(text)) {
      tone(659, 0.35, pan, 0.09); tone(880, 0.5, pan, 0.09, 'sine', 0.3);          // 列車提示音
    } else tone(item.side === '左邊' ? 520 : 660, 0.18, pan, 0.05);                 // 左右提示音
  }

  /* 3. 腳步聲 */
  function footstep(leftFoot) {
    var src = ctx.createBufferSource(); src.buffer = whiteBuffer();
    var f = ctx.createBiquadFilter(); f.type = 'lowpass'; f.frequency.value = 420;
    var g = ctx.createGain(), t = ctx.currentTime;
    g.gain.setValueAtTime(0.11, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.11);
    src.connect(f); f.connect(g); panOut(g, leftFoot ? -0.25 : 0.25);
    src.start(); src.stop(t + 0.13);
  }

  /* 4. TTS 導覽 + 沿街行走 */
  function collectItems() {
    var items = [];
    document.querySelectorAll('section[id^="seg-"]').forEach(function (sec) {
      var side = '';
      sec.querySelectorAll('h3, li').forEach(function (el) {
        if (el.tagName === 'H3') side = /左邊/.test(el.textContent) ? '左邊' : '右邊';
        else {
          var m = el.textContent.match(/^(\d+)\s*米：(.+)$/);
          if (m) items.push({ dist: +m[1], side: side, text: m[2].trim(), el: el });
        }
      });
    });
    return items.sort(function (a, b) { return a.dist - b.dist; });
  }
  function speak(text, done) {
    if (!('speechSynthesis' in window)) { later(600, done); return; }
    var u = new SpeechSynthesisUtterance(text);
    u.lang = 'yue-Hant-HK';
    var v = speechSynthesis.getVoices().filter(function (x) {
      return /^yue|^zh[-_]HK/i.test(x.lang);
    })[0];
    if (v) u.voice = v;
    var fired = false;
    function finish() { if (!fired) { fired = true; done(); } }
    u.onend = finish; u.onerror = finish;
    speechSynthesis.speak(u);
    later(Math.max(4000, text.length * 450), finish);   // 保底，防 onend 唔觸發
  }
  function walk(items, gen) {
    var i = 0, pos = 0, leftFoot = true;
    function next() {
      if (!on || gen !== walkGen) return;
      if (i >= items.length) {
        status.textContent = '沉浸模式：已行完成條街。';
        speak('行完成條街', function () {});
        return;
      }
      var item = items[i++];
      var gap = Math.max(0, item.dist - pos); pos = item.dist;
      var steps = Math.min(24, Math.max(1, Math.round(gap / 0.75)));
      var stepMs = 380, s = 0;
      (function step() {
        if (!on || gen !== walkGen) return;
        if (s < steps) { footstep(leftFoot); leftFoot = !leftFoot; s++; later(stepMs, step); return; }
        itemSound(item);
        status.textContent = '沉浸模式：' + item.dist + ' 米，' + item.side + '，' + item.text;
        later(350, function () {
          if (!on || gen !== walkGen) return;
          speak(item.dist + '米，' + item.side + '，' + item.text, next);
        });
      })();
    }
    next();
  }

  function start() {
    ctx = new (window.AudioContext || window.webkitAudioContext)();
    master = ctx.createGain(); master.gain.value = 0.9; master.connect(ctx.destination);
    var type = sceneType();
    ambience(type);
    timeWeather();
    var items = collectItems();
    var label = { main: '大街車聲', quiet: '住宅區靜', park: '公園雀聲', sea: '海邊浪聲' }[type];
    if (items.length) {
      status.textContent = '沉浸模式已開啟：' + label + '，開始沿街導覽，共 ' + items.length + ' 項。再按沉浸模式停止。';
      walk(items, ++walkGen);
    } else {
      status.textContent = '沉浸模式已開啟：' + label + '。呢頁冇沿街項目，入街道頁有聲音導覽。再按沉浸模式停止。';
    }
  }
  function stop() {
    walkGen++;
    timers.forEach(function (t) { clearInterval(t); clearTimeout(t); });
    timers = [];
    nodes.forEach(function (n) { try { n.stop(); } catch (e) {} });
    nodes = [];
    if ('speechSynthesis' in window) speechSynthesis.cancel();
    if (ctx) { ctx.close(); ctx = null; }
    status.textContent = '沉浸模式已停止。';
  }
  btn.addEventListener('click', function () {
    on = !on;
    btn.setAttribute('aria-pressed', String(on));
    if (on) start(); else stop();
  });
})();
