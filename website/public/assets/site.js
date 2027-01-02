/* The site of wizarr.dev: theme button, story, install tabs, copy button. */
(function () {
  var root = document.documentElement;
  var $ = function (s, el) { return (el || document).querySelector(s); };
  var $$ = function (s, el) { return Array.prototype.slice.call((el || document).querySelectorAll(s)); };

  /* ── Theme: follow the system until the visitor chooses ── */
  var systemDark = matchMedia('(prefers-color-scheme: dark)');
  var isDark = function () { return root.dataset.theme ? root.dataset.theme === 'dark' : systemDark.matches; };
  var themeButton = $('#theme');
  function paintTheme() {
    themeButton.setAttribute('aria-label', isDark() ? 'Use the light theme' : 'Use the dark theme');
    /* The colour of the browser bar follows the visitor's choice. */
    if (root.dataset.theme) $$('meta[name="theme-color"]').forEach(function (m) { m.content = isDark() ? '#0a0c10' : '#f1f3f6'; });
  }
  themeButton.addEventListener('click', function () {
    root.dataset.theme = isDark() ? 'light' : 'dark';
    try { localStorage.setItem('wizarr-theme', root.dataset.theme); } catch (e) {}
    paintTheme();
  });
  systemDark.addEventListener('change', paintTheme);
  paintTheme();

  /* The rest is for the home page. */
  if (!$('.story')) return;

  /* ── The example invitation ends in 7 days, as in step 1 ──
     Without JavaScript, the page shows "1 week". */
  var expires = new Date();
  expires.setDate(expires.getDate() + 7);
  $$('[data-expires]').forEach(function (el) {
    el.textContent = expires.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
  });

  /* ── Story ──────────────────────────────────────────────
     The HTML has one stage in each step. On a phone, or with reduced
     motion, it stays like that. On a desktop, live mode moves the screens
     into one sticky phone, and the scroll position selects the scene. */
  var story = $('.story');
  var stages = $$('.row > .stage');
  var wizard = $('.screen[data-part]');
  var beats = $$('.beat[data-scene]');
  var live = null, moved = [], watcher = null, scene = -1;

  function show(beat) {
    if (beat.dataset.part) wizard.dataset.part = beat.dataset.part;
    if (!live || +beat.dataset.scene === scene) return;
    scene = +beat.dataset.scene;
    live.art.className = 'art s' + scene;
    moved.forEach(function (m) {
      /* The next scene gets its boxes now, so its images load in time. */
      if (m.scene <= scene + 1) m.el.classList.add('near');
      m.el.classList.toggle('on', m.scene === scene);
    });
    live.rooms.forEach(function (r, i) { r.classList.toggle('on', i === scene); });
  }

  function start() {
    var side = document.createElement('div');
    side.innerHTML = '<div class="stage sticky"><div class="art s0"><div class="phone"><div class="glass"></div></div></div></div>';
    var stage = $('.stage', side), art = $('.art', side), glass = $('.glass', side);
    var rooms = stages.map(function (s, i) {
      var r = document.createElement('div');
      r.className = 'room room-' + i;
      stage.insertBefore(r, art);
      $$('.prop, .screen', s).forEach(function (el) {
        moved.push({ el: el, scene: i, home: el.parentNode, next: el.nextSibling });
        (el.classList.contains('screen') ? glass : art).appendChild(el);
      });
      return r;
    });
    live = { side: side, art: art, rooms: rooms };
    show(beats[0]);
    root.classList.add('live');
    story.appendChild(side);
    watcher = new IntersectionObserver(function (list) {
      list.forEach(function (e) { if (e.isIntersecting) show(e.target); });
    }, { rootMargin: '-50% 0px -50% 0px' });
    beats.forEach(function (b) { watcher.observe(b); });
    addEventListener('scroll', rail, { passive: true });
  }

  function stop() {
    watcher.disconnect();
    removeEventListener('scroll', rail);
    moved.slice().reverse().forEach(function (m) { m.el.classList.remove('on', 'near'); m.home.insertBefore(m.el, m.next); });
    live.side.remove();
    root.classList.remove('live');
    live = null; moved = []; scene = -1;
  }

  /* The red line goes from the first person to the last one, and follows
     the reader. */
  var line = $('.rail');
  function measure() {
    var who = $$('.who'), base = line.parentNode.getBoundingClientRect();
    line.style.top = who[0].getBoundingClientRect().top - base.top + 24 + 'px';
    line.style.bottom = base.bottom - who[who.length - 1].getBoundingClientRect().top - 24 + 'px';
    if (live) rail();
  }
  function rail() {
    var box = line.getBoundingClientRect();
    var done = (innerHeight / 2 - 84 - box.top) / box.height;
    line.style.setProperty('--done', Math.max(0, Math.min(1, done)).toFixed(4));
    /* A jump (Home or End key) can pass all the steps and never cross one. */
    var first = beats[0], last = beats[beats.length - 1];
    if (first.getBoundingClientRect().bottom > innerHeight / 2) show(first);
    else if (last.getBoundingClientRect().top < innerHeight / 2) show(last);
  }

  var wide = matchMedia('(min-width: 1000px) and (prefers-reduced-motion: no-preference)');
  function update() {
    if (wide.matches && !live) start();
    else if (!wide.matches && live) stop();
    measure();
  }
  wide.addEventListener('change', update);
  update();
  if (window.ResizeObserver) new ResizeObserver(measure).observe(line.parentNode);
  addEventListener('resize', measure);

  /* The buttons in the phone work: they take the reader to the next step.
     A click from the keyboard (detail 0) also moves the focus there. */
  document.addEventListener('click', function (e) {
    var go = e.target.closest('[data-go]'), part = e.target.closest('[data-part-to]');
    if (go) {
      var step = $(go.dataset.go);
      step.scrollIntoView();
      if (e.detail === 0) $('h2', step).focus({ preventScroll: true });
    } else if (part) {
      var to = part.dataset.partTo;
      wizard.dataset.part = to;
      if (live) $('.beat[data-part="' + to + '"]').scrollIntoView({ block: 'center' });
      if (e.detail === 0) setTimeout(function () { $('.part-' + to + ' [data-main]').focus({ preventScroll: true }); }, 60);
    }
  });

  /* ── Install: tabs and copy ───────────────────────────── */
  var tabs = $$('[role=tab]');
  function select(tab) {
    tabs.forEach(function (t) {
      var on = t === tab;
      t.setAttribute('aria-selected', on);
      t.tabIndex = on ? 0 : -1;
      $('#' + t.getAttribute('aria-controls')).hidden = !on;
    });
  }
  tabs.forEach(function (t, i) {
    t.addEventListener('click', function () { select(t); });
    t.addEventListener('keydown', function (e) {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      var n = tabs[(i + 1) % tabs.length];
      select(n); n.focus();
    });
  });

  var copy = $('#copy'), copyLabel = $('span', copy), copyStatus = $('#copy-status'), timer;
  function fallbackCopy(text) {
    var t = document.createElement('textarea');
    t.value = text;
    t.className = 'vh';
    document.body.appendChild(t);
    t.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) {}
    t.remove();
    copy.focus({ preventScroll: true });
    return ok;
  }
  function copied(ok) {
    copyLabel.textContent = ok ? 'Copied' : 'Not copied';
    $('use', copy).setAttribute('href', ok ? '#i-check' : '#i-copy');
    copyStatus.textContent = ok ? 'The snippet is on the clipboard.' : 'The browser blocked the copy. Select the text and copy it.';
    clearTimeout(timer);
    timer = setTimeout(function () {
      copyLabel.textContent = 'Copy';
      $('use', copy).setAttribute('href', '#i-copy');
      copyStatus.textContent = '';
    }, 2500);
  }
  copy.addEventListener('click', function () {
    var text = $('[role=tabpanel]:not([hidden]) code').textContent + '\n';
    if (navigator.clipboard && isSecureContext) navigator.clipboard.writeText(text).then(function () { copied(true); }, function () { copied(fallbackCopy(text)); });
    else copied(fallbackCopy(text));
  });
})();
