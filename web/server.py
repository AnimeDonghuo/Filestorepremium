import time
from aiohttp import web
from database import db
from utils.helpers import shorten_url
from utils.api_post import create_and_link
import config


def _client_ip(request: web.Request) -> str:
    xff = request.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.remote or "unknown"


def _html_page(title: str, body: str) -> web.Response:
    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
  body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
       background:#0f172a;color:#e2e8f0;font-family:system-ui,-apple-system,sans-serif;padding:16px}}
  .card{{max-width:440px;width:100%;background:#1e293b;border:1px solid #334155;
         border-radius:16px;padding:28px;text-align:center;box-shadow:0 10px 30px rgba(0,0,0,.35)}}
  h1{{margin:0 0 12px;font-size:1.35rem}}
  p{{color:#cbd5e1;line-height:1.5;font-size:.95rem}}
  .btn{{display:inline-block;margin-top:16px;padding:12px 24px;border-radius:10px;
        background:#3b82f6;color:#fff;text-decoration:none;font-weight:600;border:none;cursor:pointer;font-size:.95rem}}
  .btn:hover{{background:#2563eb}}
  .btn-ok{{background:#10b981}}
  .err{{color:#f87171}}
  .badge{{display:inline-block;padding:4px 10px;border-radius:999px;background:#334155;font-size:.8rem;margin-bottom:12px}}
</style>
</head>
<body><div class="card">{body}</div></body>
</html>"""
    return web.Response(text=html, content_type="text/html")


def _mini_app_page(title: str, bot_username: str = "") -> web.Response:
    html = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0f172a">
<title>@TITLE@</title>
<!-- Monetag Mini App SDK - zone 12589689 (Rewarded Interstitial/Popup, In-app Interstitial) -->
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script src='//libtl.com/sdk.js' data-zone='12589689' data-sdk='show_12589689'></script>
<style>
  *{box-sizing:border-box}
  body{margin:0;background:#0f172a;color:#e2e8f0;font-family:system-ui,-apple-system,sans-serif;min-height:100vh}
  .wrap{max-width:520px;margin:0 auto;padding:18px 14px 90px;min-height:100vh;display:flex;flex-direction:column}
  header{display:flex;align-items:center;gap:12px;margin-bottom:14px}
  .logo{width:46px;height:46px;border-radius:14px;background:linear-gradient(135deg,#2563eb,#7c3aed);display:flex;align-items:center;justify-content:center;font-size:1.5rem;flex:none}
  header h1{font-size:1.15rem;margin:0;line-height:1.2}
  header p{margin:2px 0 0;color:#94a3b8;font-size:.75rem}
  .search{position:relative;margin-bottom:12px}
  .search input{width:100%;padding:12px 14px;border-radius:12px;border:1px solid #334155;background:#1e293b;color:#e2e8f0;font-size:.95rem;outline:none}
  .search input:focus{border-color:#3b82f6}
  .search button{position:absolute;right:6px;top:6px;background:#3b82f6;border:none;color:#fff;padding:9px 14px;border-radius:9px;font-weight:700;cursor:pointer;font-size:.8rem}
  .stats{display:flex;gap:8px;margin-bottom:12px}
  .stat{flex:1;background:#1e293b;border:1px solid #334155;border-radius:12px;padding:10px 6px;text-align:center}
  .stat b{display:block;font-size:1.05rem;color:#93c5fd}
  .stat span{font-size:.68rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.05em}
  .grid{display:flex;flex-direction:column;gap:10px}
  .card-item{display:block;background:#1e293b;border:1px solid #334155;border-radius:14px;padding:12px 14px;text-decoration:none;color:#e2e8f0;cursor:pointer;transition:border-color .15s, transform .12s}
  .card-item:active{transform:scale(.985)}
  .card-item:hover{border-color:#3b82f6}
  .card-item h3{margin:0 0 4px;font-size:.95rem;line-height:1.35}
  .card-item .meta{display:flex;align-items:center;gap:8px;color:#94a3b8;font-size:.74rem;flex-wrap:wrap}
  .pill{background:#0f172a;border:1px solid #334155;border-radius:999px;padding:1px 9px;font-size:.68rem;color:#c4b5fd}
  .empty{text-align:center;color:#94a3b8;padding:36px 10px;border:1px dashed #334155;border-radius:14px}
  .btn-ad{position:fixed;left:50%;transform:translateX(-50%);bottom:14px;background:#10b981;color:#04120a;border-radius:14px;padding:12px 22px;font-weight:800;font-size:.9rem;border:none;cursor:pointer;box-shadow:0 10px 30px rgba(16,185,129,.35);z-index:10}
  footer{margin-top:auto;padding-top:16px;text-align:center;color:#64748b;font-size:.68rem}
  #view-status{text-align:center;color:#64748b;font-size:.7rem;margin-bottom:8px}
  .ad-status{text-align:center;color:#fbbf24;font-size:.72rem;margin-bottom:8px}
  .ad-gate{display:none;position:fixed;inset:0;background:rgba(15,23,42,.95);z-index:40;align-items:center;justify-content:center;padding:18px}
  .ad-gate.on{display:flex}
  .ad-gate-card{max-width:380px;width:100%;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:24px;text-align:center;box-shadow:0 20px 60px rgba(0,0,0,.45)}
  .ad-gate-card h2{margin:0 0 8px;font-size:1.15rem}
  .ad-gate-card p{color:#cbd5e1;font-size:.88rem;line-height:1.5;margin:0 0 14px}
  .ad-gate-count{font-size:2rem;font-weight:800;color:#93c5fd;letter-spacing:.02em;margin-bottom:14px}
  .ad-gate-count small{font-size:.78rem;color:#94a3b8;font-weight:600;letter-spacing:0}
  .ad-ok{background:#10b981;color:#04120a;border:none;border-radius:12px;padding:12px 20px;font-weight:800;cursor:pointer;font-size:.9rem}
  .ads-done{display:none;position:fixed;inset:0;background:rgba(15,23,42,.97);z-index:40;align-items:center;justify-content:center;padding:22px}
  .ads-done.on{display:flex}
  .ads-done-card{max-width:380px;width:100%;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:26px 22px;text-align:center;box-shadow:0 20px 60px rgba(0,0,0,.45)}
  .ads-done-ic{font-size:2.4rem;line-height:1;margin-bottom:10px}
  .ads-done-card h2{color:#10b981;margin:0 0 8px;font-size:1.45rem;letter-spacing:.02em}
  .ads-done-card p{color:#cbd5e1;font-size:.9rem;line-height:1.55;margin:0 0 16px}
  .ads-done-hint{margin-top:16px;font-size:.7rem;color:#94a3b8;line-height:1.5}
  .btn-continue{display:inline-block;background:#3b82f6;color:#fff;text-decoration:none;padding:14px 26px;border-radius:14px;font-weight:800;font-size:1.02rem;box-shadow:0 10px 30px rgba(59,130,246,.4);transition:transform .12s}
  .btn-continue:active{transform:scale(.97)}
  .btn-continue:disabled{opacity:.6;cursor:default;box-shadow:none}
  .ad-status b{color:#fbbf24}
</style>
</head>
<body data-bot-username="@BOTUSERNAME@">
<div class="wrap">
  <header>
    <div class="logo">🎬</div>
    <div><h1>@TITLE@</h1><p>Search donghua &amp; anime</p></div>
  </header>
  <div class="search" id="searchBox"><input id="q" type="text" placeholder="Search posts…" autocomplete="off"><button type="button" id="go">Find</button></div>
  <div class="stats" id="statsBox">
    <div class="stat"><b id="s-views">–</b><span>Views</span></div>
    <div class="stat"><b id="s-conv">–</b><span>Conversions</span></div>
    <div class="stat"><b id="s-posts">–</b><span>Posts</span></div>
  </div>
  <div class="ad-status" id="adStatus" style="display:none">Watch at least 2 ads to open posts</div>
  <div class="grid" id="grid"></div>
  <div id="view-status">Recording view…</div>
  <footer>File Store Premium · @BOTUSERNAME@</footer>
</div>

<!-- Ad gate overlay -->
<div class="ad-gate" id="adGate">
  <div class="ad-gate-card">
    <h2>📺 Ads Required</h2>
    <p>You need at least <b><span id="gateNeed">2</span> ads</b> before opening a post from the Mini App.<br>
    Keep this tab open while the ads play.</p>
    <div class="ad-gate-count" id="adCount">0<small> / 2 ads</small></div>
    <div class="ad-gate-btns">
      <button class="ad-ok" id="gateWatchBtn" type="button">📺 Watch Ad</button>
    </div>
    <p style="margin-top:14px;font-size:.7rem;color:#94a3b8">Don't close this tab between ads — the ads count for this session only.</p>
  </div>
</div>

<!-- Ads mode: post verified / Get File -->
<div class="ads-done" id="adsDone">
  <div class="ads-done-card">
    <div class="ads-done-ic">✅</div>
    <h2>Ads Complete</h2>
    <p>You watched the required <b><span id="doneNeed">2</span> ads</b>.<br>Tap <b>Get File</b> to continue in Telegram and get your post.</p>
    <a class="btn-continue" id="getFileBtn" href="#" style="display:none">Get File</a>
    <p class="ads-done-hint">Button not working? Close this screen and tap the link in Telegram.</p>
  </div>
</div>

<button class="btn-ad" id="adBtn" type="button">📺 Watch Ad</button>
<script>
(function(){
  // ---------------- state ----------------
  // Tracked PER SESSION (the ads token in the URL) — a real Mini App session is
  // identified by its URL. On every activation we re-read the URL and re-init,
  // so a stale page from an earlier session can never deliver the wrong post.
  var theGrid = document.getElementById('grid');
  var q = document.getElementById('q');
  var statusEl = document.getElementById('view-status');
  var adStatus = document.getElementById('adStatus');
  var gate = document.getElementById('adGate');
  var countEl = document.getElementById('adCount');
  var searchBox = document.getElementById('searchBox');
  var statsBox = document.getElementById('statsBox');
  var doneOverlay = document.getElementById('adsDone');
  var getFileBtn = document.getElementById('getFileBtn');
  var floating = document.getElementById('adBtn');
  var gateBtn = document.getElementById('gateWatchBtn');

  var REQUIRED_ADS = 2;
  // REQUIRED_ADS/AD_WAIT_SECONDS mirror the bot settings (ads_count 2, ads_seconds 8).
  var REQUIRED_ADS = 2;       // overridden by the server session
  var AD_WAIT_SECONDS = 8;   // minimum wait before an ad counts — the monetag ad's runtime
  var adCount = 0;           // current unverified ad count for this ads-session (never rewinds)
  var adToken = null;         // current ads session token (from URL) — null in search mode
  var adPlaying = false;      // true while an ad is on its wait timer
  var adRemaining = 0;
  var adTimerId = null;

  // ---------------- helpers ----------------
  function postJSON(path, payload){
    return fetch(path, {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(payload || {})}).then(function(r){ return r.json().catch(function(){ return {}; }); })
      .catch(function(){ return {}; });
  }
  function getJSON(path){
    return fetch(path, {cache:'no-store'}).then(function(r){ return r.json().catch(function(){ return {}; }); })
      .catch(function(){ return {}; });
  }
  function getAdsToken(){
    try { return new URLSearchParams(window.location.search).get('ads'); } catch(e) { return null; }
  }
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  function openUrl(url){
    // Inside a Telegram Mini App, hand the link to Telegram's WebApp SDK so the
    // file opens inside the app; fall back to a plain new-tab open elsewhere.
    try {
      if (window.Telegram && window.Telegram.WebApp && typeof window.Telegram.WebApp.openLink === 'function') {
        window.Telegram.WebApp.openLink(url);
        return;
      }
    } catch(e) {}
    window.open(url, '_blank');
  }

  // ---------------- ads count persistence ----------------
  // The count lives in three places, in increasing order of durability:
  //   1. sessionStorage (same tab) — instant restore, survives back-navigation
  //   2. server session (api/app/session) — survives full close/reopen
  //   3. server verify_session.verified — final gate, set only by verify-ads
  // Any of them showing a count must NEVER be rewound by a re-init.
  function adsStorageKey(token){ return 'ads_count_' + token; }
  function getStoredCount(token){
    try {
      var n = parseInt(sessionStorage.getItem(adsStorageKey(token)), 10);
      return isNaN(n) ? 0 : n;
    } catch(e) { return 0; }
  }
  function setStoredCount(token, n){
    try { sessionStorage.setItem(adsStorageKey(token), String(n)); } catch(e) {}
  }
  function clearStoredCount(token){
    try { sessionStorage.removeItem(adsStorageKey(token)); } catch(e) {}
  }

  function updateGate(){
    // Overlay shows ONLY in ads mode (ads-session from a Telegram button) —
    // the user clicks the button until the counter is complete. Once complete
    // the gate is hidden and the done overlay takes over.
    var belowMin = adCount < REQUIRED_ADS;
    var showGate = !!adToken && belowMin;
    if (countEl) countEl.innerHTML = adCount + '<small> / ' + REQUIRED_ADS + ' ads</small>';
    var gateNeed = document.getElementById('gateNeed');
    if (gateNeed) gateNeed.textContent = REQUIRED_ADS;
    var doneNeed = document.getElementById('doneNeed');
    if (doneNeed) doneNeed.textContent = REQUIRED_ADS;
    if (adStatus) adStatus.style.display = (adToken && belowMin) ? 'block' : 'none';
    if (gate) { if (showGate) { gate.classList.add('on'); } else { gate.classList.remove('on'); } }
  }
  function updateAdBtn(){
    var belowMin = adCount < REQUIRED_ADS;
    var label;
    if (adCount >= REQUIRED_ADS) {
      label = '✓ Ads complete';
    } else if (adPlaying) {
      label = '⏳ Ad playing… (' + adRemaining + 's)';
    } else {
      label = '📺 Watch Ad (' + (REQUIRED_ADS - adCount) + ' left)';
    }
    if (gateBtn) { gateBtn.disabled = !belowMin || adPlaying; gateBtn.textContent = label; }
    if (floating) { floating.disabled = !belowMin || adPlaying; floating.textContent = label; }
  }
  function countAd(){
    adCount = Math.min(REQUIRED_ADS, adCount + 1);
    postJSON('/api/app/conversion', {detail:'monetag_ad', sdk_shown: 1});
    if (adToken) {
      setStoredCount(adToken, adCount);
      postJSON('/api/app/ads-progress', {token: adToken, count: adCount});
    }
    updateGate();
  }

  // ---------------- Monetag SDK ----------------
  // The SDK shows the ad interstitial; no close callback is available, so an
  // ad counts only after the ad's wait is over (or when the user closes it).
  // There is no auto-run, no redirect — the user clicks the button each time.
  function showSdkAd(){
    try{
      var fn = window.show_12589689;
      if (typeof fn === 'function') { fn(); return true; }
    }catch(e){}
    try{
      var fn2 = (window.Monetag && window.Monetag.show_12589689);
      if (typeof fn2 === 'function') { fn2(); return true; }
    }catch(e){}
    return false;
  }

  function finishAds(token, botUsername, reason){
    // The user has watched the required ads — show the done screen IMMEDIATELY.
    // Never leave the page blank: regardless of what verify-ads returns, the
    // done overlay must be the final state. The server-side verification is
    // settled in the background.
    clearInterval(adTimerId); adPlaying = false;
    if (gate) gate.classList.remove('on');
    if (floating) floating.style.display = 'none';
    if (adStatus) adStatus.style.display = 'none';
    if (doneOverlay) doneOverlay.classList.add('on');
    var getFile = document.getElementById('getFileBtn');
    if (getFile) {
      var tgUrl = botUsername ? ('https://t.me/' + botUsername + '?start=v_' + encodeURIComponent(token)) : '';
      getFile.setAttribute('href', tgUrl || '#');
      getFile.style.display = 'inline-block';
      getFile.disabled = false;
      getFile.textContent = 'Get File';
      getFile.onclick = function(e){
        e.preventDefault();
        // One-shot: disable right away so a stale click can't re-send another post.
        var el = this;
        el.disabled = true;
        el.textContent = '✓ Opening your file…';
        if (tgUrl) openUrl(tgUrl);
      };
    }
    // Verify server-side in the background — never hide the done screen if
    // this fails; the session already carries the count from ads-progress.
    postJSON('/api/app/verify-ads', {token: token, ads: REQUIRED_ADS}).then(function(res){
      try {
        if (res && res.status === 'ok') { clearStoredCount(token); return; }
      } catch(e){}
      // Verification rejected (rare) — keep the done screen; the session
      // already holds the progress, and the user can retry from Telegram.
    }).catch(function(){});
  }

  function playAd(){
    if (adPlaying) return;                     // one ad at a time
    if (adCount >= REQUIRED_ADS) return;        // complete — nothing left to play
    adPlaying = true;
    adRemaining = AD_WAIT_SECONDS;
    updateAdBtn();
    showSdkAd();                               // opens the monetag interstitial
    clearInterval(adTimerId);
    adTimerId = setInterval(function(){
      adRemaining--;
      if (adRemaining > 0) { updateAdBtn(); return; }
      clearInterval(adTimerId);
      adPlaying = false;
      countAd();
      updateAdBtn();
      if (adCount >= REQUIRED_ADS && adToken) {
        // Ads complete — show the done screen right away.
        finishAds(adToken, document.body.getAttribute('data-bot-username') || '', 'ads-complete');
      }
    }, 1000);
  }
  function watchAd(btn){
    if (floating) floating.disabled = true;
    if (gateBtn) gateBtn.disabled = true;
    playAd();
  }

  function hideAdsDone(){
    if (doneOverlay) doneOverlay.classList.remove('on');
    if (getFileBtn) {
      getFileBtn.style.display = 'none';
      getFileBtn.removeAttribute('href');
      getFileBtn.onclick = null;
      getFileBtn.disabled = false;
      getFileBtn.textContent = 'Get File';
    }
  }

  function setupAdsMode(){
    var token = getAdsToken();
    adToken = token;

    var botUsername = document.body.getAttribute('data-bot-username') || '';
    if (searchBox) searchBox.style.display = 'none';
    if (statsBox) statsBox.style.display = 'none';
    if (theGrid) theGrid.style.display = 'none';
    if (statusEl) statusEl.style.display = 'none';
    if (floating) floating.style.display = 'none';

    // Instant restore from this tab's sessionStorage so a back-navigation
    // never rewinds the counter to 0/2. The server session below is checked
    // next and is the source of truth (it survives even a full close/reopen).
    adCount = Math.min(REQUIRED_ADS, Math.max(0, getStoredCount(token)));
    if (adCount >= REQUIRED_ADS) {
      // Ads already complete in this tab — settle immediately, no gate.
      if (gate) gate.classList.remove('on');
      if (adStatus) adStatus.style.display = 'none';
      finishAds(token, botUsername, 'restored-complete');
      return;
    }
    updateGate();
    updateAdBtn();

    getJSON('/api/app/session?token=' + encodeURIComponent(token)).then(function(res){
      if (adToken !== token) return;
      var ok = res && res.status === 'ok';
      if (ok) {
        // Server is the source of truth for how many ads are required and how long each waits.
        if (res.required) REQUIRED_ADS = Math.max(1, Math.min(10, parseInt(res.required, 10) || 2));
        if (res.wait_secs) AD_WAIT_SECONDS = Math.max(1, Math.min(120, parseInt(res.wait_secs, 10) || 8));
      }
      var liveCount = ok ? Math.min(REQUIRED_ADS, Math.max(0, parseInt(res.ad_views, 10) || 0)) : 0;
      if (adCount < liveCount) {
        adCount = liveCount;
        setStoredCount(token, adCount);
      }
      var verified = ok && res.verified;
      var done = !!verified || adCount >= REQUIRED_ADS;
      if (done) {
        // Verified server-side or counted complete — finish immediately.
        // Never strand the user on a blank screen.
        if (adCount < REQUIRED_ADS) { adCount = REQUIRED_ADS; }
        finishAds(token, botUsername, verified ? 'verified' : 'restored-complete');
        return;
      }
      updateGate();
      updateAdBtn();
      // No auto-play: the user clicks 📺 Watch Ad each time. Nothing starts
      // on its own — no auto-run, no redirect, no loop.
    }).catch(function(){
      if (adToken !== token) return;
      if (adCount >= REQUIRED_ADS) { finishAds(token, botUsername, 'offline-complete'); return; }
      updateGate();
      updateAdBtn();
    });
  }

  function setupSearchMode(){
    adToken = null;
    adCount = 0;
    adPlaying = false;
    clearInterval(adTimerId);
    hideAdsDone();

    if (searchBox) searchBox.style.display = '';
    if (statsBox) statsBox.style.display = '';
    if (theGrid) theGrid.style.display = '';
    if (statusEl) statusEl.style.display = '';
    if (floating) floating.style.display = '';
    if (gate) gate.classList.remove('on');
    if (adStatus) adStatus.style.display = 'none';

    loadPosts(q.value.trim());
    updateGate();
  }

  // ---------------- search (search mode only) ----------------
  function render(list){
    if(!list || !list.length){
      theGrid.innerHTML = '<div class="empty">No posts found. Try a different search.</div>';
      return;
    }
    theGrid.innerHTML = list.map(function(p){
      var sub = p.season || ''; var ep = p.ep || '';
      var epTxt = sub && ep ? sub + ' · E' + ep : (ep ? 'Ep ' + ep : (sub || ''));
      var meta = [];
      if(p.quality) meta.push('#' + p.quality);
      if(epTxt) meta.push(epTxt);
      return '<a class="card-item" href="#" data-url="' + esc(p.url || '#') + '">' +
        '<h3>' + esc(p.title || 'Release') + '</h3>' +
        '<div class="meta"><span class="pill">' + esc(meta.join(' · ')) + '</span></div></a>';
    }).join('');
    theGrid.querySelectorAll('a.card-item').forEach(function(el){
      el.addEventListener('click', function(e){
        e.preventDefault();
        var url = el.getAttribute('data-url');
        if (adCount >= REQUIRED_ADS) {
          openUrl(url);
        } else {
          updateGate();
        }
      });
    });
  }
  function loadPosts(query){
    var bust = '_=' + Date.now() + '_' + Math.floor(Math.random()*1000000);
    var url = '/api/app/posts' + (query ? '?q=' + encodeURIComponent(query) + '&' + bust : '?' + bust);
    getJSON(url).then(function(data){
      if(adToken || !data) return;   // ads mode or fetch failed — skip re-render
      if(data && data.posts) render(data.posts);
      else render([]);
    }).catch(function(){ if(!adToken) render([]); });
  }
  function runSearch(){ loadPosts(q.value.trim()); }

  var recordedView = false;
  function recordView(){
    if (recordedView) return;
    recordedView = true;
    postJSON('/api/app/view', {detail:'mini_app_open'}).then(function(){
      if (!adToken) statusEl.textContent = 'View recorded ✓';
    });
  }

  function refreshStats(){
    getJSON('/api/app/stats').then(function(d){
      if(!d) return;
      document.getElementById('s-views').textContent = d.views ?? '–';
      document.getElementById('s-conv').textContent = d.conversions ?? '–';
      document.getElementById('s-posts').textContent = d.posts ?? '–';
    });
  }

  // ---------------- dispatcher, runs on EVERY activation ----------------
  function init(){
    adToken = getAdsToken();
    if (adToken) setupAdsMode();
    else setupSearchMode();
    recordView();
    refreshStats();
  }

  window.addEventListener('load', init);
  document.addEventListener('visibilitychange', function(){ if (!document.hidden) init(); });
  window.addEventListener('pageshow', function(){ init(); });

  // Wire buttons once (they persist across init())
  if (floating) floating.addEventListener('click', function(){ watchAd(this); });
  if (gateBtn) gateBtn.addEventListener('click', function(){ watchAd(this); });
  if (q) q.addEventListener('keydown', function(e){ if(e.key === 'Enter') runSearch(); });
  var goBtn = document.getElementById('go');
  if (goBtn) goBtn.addEventListener('click', runSearch);

  init();
})();
</script>
</body>
</html>"""
    html = html.replace('@TITLE@', title).replace('@BOTUSERNAME@', bot_username)
    return web.Response(text=html, content_type="text/html")


def create_web_app(bot_username_getter, bot_client_getter=None) -> web.Application:
    app = web.Application()

    async def health(_request: web.Request):
        return web.json_response({"status": "ok", "service": "filestore-premium-bot"})

    async def go_short(request: web.Request):
        token = request.match_info["token"]
        sess = await db.get_verify_session(token)
        if not sess or sess.get("mode") != "shortener":
            return _html_page("Invalid Link", "<h1 class='err'>Invalid or expired verification link.</h1><p>Please request a new link in Telegram.</p>")

        settings = await db.get_settings()
        if not settings.get("shortener_enabled"):
            return _html_page("Disabled", "<h1>Shortener verification is currently disabled.</h1><p>Please choose another method in Telegram.</p>")

        ip = _client_ip(request)
        ua = request.headers.get("User-Agent", "")
        await db.update_verify_session(token, ip=ip, user_agent=ua, started_at=int(time.time()))

        cb_url = f"{config.BASE_URL}/cb/short/{token}"
        short = await shorten_url(settings.get("shortener_url", ""), settings.get("shortener_api", ""), cb_url)
        if not short:
            return _html_page("Error", "<h1 class='err'>Shortener failed to generate a link.</h1><p>Please contact the bot owner or try another verification option.</p>")
        raise web.HTTPFound(short)

    async def cb_short(request: web.Request):
        token = request.match_info["token"]
        sess = await db.get_verify_session(token)
        if not sess or sess.get("mode") != "shortener":
            return _html_page("Invalid Link", "<h1 class='err'>Invalid or expired verification link.</h1>")

        ip = _client_ip(request)
        ua = request.headers.get("User-Agent", "")
        started_at = sess.get("started_at", 0)
        elapsed = int(time.time()) - started_at

        # Anti-bypass: IP + Browser match + minimum solve time
        if not started_at or ip != sess.get("ip") or ua != sess.get("user_agent"):
            return _html_page(
                "Bypass Detected",
                "<h1 class='err'>Nice Try!</h1>"
                "<p><b>Don't try to be smart!</b> Please complete the verification originally instead of using bypass bots or bypassing tools.</p>",
            )
        if elapsed < config.MIN_SHORTENER_SECONDS:
            return _html_page(
                "Too Fast",
                "<h1 class='err'>Verification Too Fast</h1>"
                "<p><b>Don't try to be smart!</b> Please complete the verification originally instead of using bypass bots or bypassing tools.</p>",
            )

        first_verify = not sess.get("verified")
        await db.update_verify_session(token, verified=True)
        if first_verify:
            if sess.get("post_code"):
                await db.inc_verify_count(sess["post_code"])
            # Remember this verification — shortener for THIS post unlocks
            # only this post (the remembered post is one per user).
            try:
                if sess.get("user_id") and sess.get("post_code"):
                    await db.set_user_verified(
                        sess["user_id"], sess["post_code"],
                        quality_filter=sess.get("quality_filter") or "",
                        mode="shortener",
                    )
            except Exception:
                pass
        username = bot_username_getter()
        tg_url = f"https://t.me/{username}?start=v_{token}"
        return _html_page(
            "Verified",
            "<h1>Verification Complete!</h1>"
            "<p>Tap the button below to receive your file in Telegram.</p>"
            f"<a class='btn btn-ok' href='{tg_url}'>Get File</a>",
        )

    async def go_ads(request: web.Request):
        token = request.match_info["token"]
        sess = await db.get_verify_session(token)
        if not sess or sess.get("mode") != "ads":
            return _html_page("Invalid Link", "<h1 class='err'>Invalid or expired verification link.</h1>")

        settings = await db.get_settings()
        ad_url = settings.get("ads_url", "").strip()
        total_ads = int(settings.get("ads_count", 2) or 2)
        wait_secs = int(settings.get("ads_seconds", 8) or 8)
        if not settings.get("ads_enabled") or not ad_url:
            return _html_page("Disabled", "<h1>Ad verification is currently disabled.</h1>")

        step = sess.get("ad_step", 0)
        if step >= total_ads or sess.get("verified"):
            username = bot_username_getter()
            tg_url = f"https://t.me/{username}?start=v_{token}"
            return _html_page(
                "Unlocked",
                f"<h1>All {total_ads} Ads Completed!</h1>"
                "<p>Tap below to unlock your file in Telegram.</p>"
                f"<a class='btn btn-ok' href='{tg_url}'>Get File</a>",
            )

        next_step = step + 1
        last = next_step >= total_ads

        # Record when this ad page was served (+ IP/UA) so /cb/ads can enforce
        # the user actually stayed here for the wait time.
        ip = _client_ip(request)
        ua = request.headers.get("User-Agent", "")
        await db.update_verify_session(
            token, ad_shown_at=int(time.time()), ad_ip=ip, ad_ua=ua, ad_step=step,
        )

        body = (
            f"<div class='badge'>Ad {next_step} of {total_ads}</div>"
            f"<h1>Watch Sponsor Ad #{next_step}</h1>"
            "<p>Tap <b>Open Ad</b>. Keep this page open <b>and</b> the sponsor page open — the button only appears "
            "after the timer finishes. Do NOT close the tab in between.</p>"
            f"<button class='btn' type='button' onclick=\"openAd()\">Open Ad</button>"
            f"<div id='timer' style='margin-top:14px;color:#93c5fd'></div>"
            f"<form method='post' action='/cb/ads/{token}' style='margin-top:12px'>"
            f"<button id='nextBtn' class='btn btn-ok' type='submit' style='display:none'>"
            f"{'Finish & Get File' if last else 'Continue to Ad ' + str(next_step + 1)}</button></form>"
            "<script>"
            "function openAd(){"
            "  var w=window.open('" + ad_url + "','adwin','width=420,height=640');"
            "  var n=" + str(wait_secs) + ";"
            "  var t=document.getElementById('timer');"
            "  t.textContent='Wait '+n+'s…';"
            "  var iv=setInterval(function(){"
            "    n--; if(n>0){t.textContent='Wait '+n+'s…';}"
            "    else{clearInterval(iv);t.textContent='Done — you may continue.';"
            "      document.getElementById('nextBtn').style.display='inline-block';"
            "      if(w){try{w.focus();}catch(e){}}"
            "    }"
            "  },1000);"
            "}"
            "</script>"
        )
        return _html_page(f"Watch Ad {next_step}/{total_ads}", body)

    async def cb_ads(request: web.Request):
        token = request.match_info["token"]
        sess = await db.get_verify_session(token)
        if not sess or sess.get("mode") != "ads":
            return _html_page("Invalid Link", "<h1 class='err'>Invalid or expired session.</h1>")
        settings = await db.get_settings()
        total_ads = int(settings.get("ads_count", 2) or 2)
        wait_secs = int(settings.get("ads_seconds", 8) or 8)

        ip = _client_ip(request)
        ua = request.headers.get("User-Agent", "")
        shown_at = sess.get("ad_shown_at", 0)
        elapsed = int(time.time()) - shown_at

        # Anti-bypass: the user must have actually stayed on the ad page for
        # the whole wait time (same IP + UA, same session) before we can move on.
        if not shown_at or ip != sess.get("ad_ip") or ua != sess.get("ad_ua"):
            return _html_page(
                "Bypass Detected",
                "<h1 class='err'>Nice Try!</h1>"
                "<p><b>Don't try to be smart!</b> Please stay on the ad page until the timer finishes.</p>",
            )
        if elapsed < wait_secs:
            return _html_page(
                "Too Fast",
                "<h1 class='err'>Wait For The Timer</h1>"
                f"<p>You must stay on the ad page for <b>{wait_secs}s</b> before continuing ({elapsed}s elapsed).</p>"
                "<p><i>Note: Monetag might not accept click-and-come-back flows — please just wait.</i></p>",
            )

        new_step = min(total_ads, sess.get("ad_step", 0) + 1)
        verified = new_step >= total_ads
        first_verify = verified and not sess.get("verified")
        await db.update_verify_session(token, ad_step=new_step, verified=verified)
        if first_verify:
            if sess.get("post_code"):
                await db.inc_verify_count(sess["post_code"])
            # Remember this verification — ads for THIS post unlock only this
            # post (the remembered post is one per user).
            try:
                if sess.get("user_id") and sess.get("post_code"):
                    await db.set_user_verified(
                        sess["user_id"], sess["post_code"],
                        quality_filter=sess.get("quality_filter") or "",
                        mode="ads",
                    )
            except Exception:
                pass
        raise web.HTTPFound(f"/go/ads/{token}")

    # ---------- AUTO-POST API (external site integration) ----------

    async def api_post(request: web.Request):
        """Auto-post API — download the URL, create the post (name/season/ep/quality), link it.

        Auth: the caller must send ``Authorization: Bearer <API_POST_TOKEN>``.
        The endpoint refuses to serve when no token is configured — that
        would otherwise let anyone upload files to the store.
        """
        token_expected = getattr(config, "API_POST_TOKEN", "")
        if not token_expected:
            return web.json_response(
                {"error": "API disabled: set API_POST_TOKEN in the environment and restart the bot"},
                status=503,
            )
        auth = request.headers.get("Authorization", "")
        if auth != f"Bearer {token_expected}":
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        url = (body.get("url") or "").strip()
        if not url:
            return web.json_response({"error": "url required"}, status=400)

        client = bot_client_getter() if bot_client_getter else None
        if client is None or not getattr(client, "me", None):
            return web.json_response({"error": "bot not ready yet"}, status=503)

        job = {
            "url": url,
            "title": (body.get("title") or "").strip(),
            "season": (body.get("season") or "").strip(),
            "ep": (body.get("ep") or body.get("episode") or "").strip(),
            "quality": (body.get("quality") or "").strip(),
            "caption": (body.get("caption") or "").strip(),
            "type": (body.get("type") or "").strip(),
            # Optional DB channel pin — the post is stored in (and linked from)
            # this channel instead of the primary one. Accepts a t.me link or
            # a -100… channel id.
            "channel": (body.get("channel") or body.get("db") or "").strip(),
        }
        try:
            result = await create_and_link(client, job)
        except Exception as e:
            return web.json_response({"error": f"server error: {e}"}, status=500)
        if result.get("status") != "ok":
            return web.json_response({"error": result.get("error", "failed")}, status=400)
        return web.json_response(result)

    # ---------- MINI APP ----------

    async def app_page(_request: web.Request):
        try:
            username = bot_username_getter() or ""
        except Exception:
            username = ""
        return _mini_app_page("File Store Premium", username)

    async def app_posts(request: web.Request):
        q = (request.query.get("q") or "").strip()
        limit = min(30, int(request.query.get("limit", 20) or 20))
        try:
            if q:
                posts = await db.search_posts(q, limit=limit)
            else:
                cursor = db.posts.find({}).sort("uploaded_at", -1).limit(limit)
                posts = [p async for p in cursor]
        except Exception:
            posts = []
        username = bot_username_getter()
        items = []
        for p in posts:
            code = p.get("code", "")
            items.append({
                "title": p.get("title") or "Release",
                "season": p.get("season") or "",
                "ep": p.get("ep") or "",
                "quality": p.get("quality") or "",
                "url": f"https://t.me/{username}?start={code}" if code else "",
            })
        return web.json_response({"posts": items})

    async def app_view(request: web.Request):
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        try:
            await db.record_mini_app_view("view", str(payload.get("detail", "mini_app_open"))[:80])
        except Exception:
            pass
        return web.json_response({"status": "ok"})

    async def app_conversion(request: web.Request):
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        try:
            await db.record_mini_app_view("conversion", str(payload.get("detail", "monetag_ad"))[:80])
        except Exception:
            pass
        return web.json_response({"status": "ok"})

    async def app_session(request: web.Request):
        token = (request.query.get("token") or "").strip()
        if not token:
            return web.json_response({"status": "missing"})
        try:
            sess = await db.get_verify_session(token)
        except Exception:
            sess = None
        if not sess:
            return web.json_response({"status": "missing"})
        try:
            ad_views = int(sess.get("ad_views") or 0)
        except Exception:
            ad_views = 0
        try:
            settings = await db.get_settings()
            required = int(settings.get("ads_count", 2) or 2)
            wait_secs = int(settings.get("ads_seconds", 8) or 8)
        except Exception:
            required, wait_secs = 2, 8
        return web.json_response({
            "status": "ok",
            "mode": sess.get("mode") or "",
            "verified": bool(sess.get("verified")),
            "ad_views": ad_views,
            "required": required,
            "wait_secs": wait_secs,
        })

    async def app_ads_progress(request: web.Request):
        """Record the in-progress ad count for an ads session.

        Monotonic: never rewinds the stored count, so a back-navigation or
        page refresh cannot make the gate re-show 0/2 — the count reported
        here is only allowed to move forward.
        """
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        token = str(payload.get("token") or "").strip()
        try:
            count = int(payload.get("count") or 0)
        except Exception:
            count = 0
        if not token:
            return web.json_response({"status": "error", "error": "missing token"}, status=400)
        sess = await db.get_verify_session(token)
        if not sess or sess.get("mode") != "ads":
            return web.json_response({"status": "error", "error": "session not found"}, status=404)
        try:
            settings = await db.get_settings()
            max_ads = int(settings.get("ads_count", 2) or 2)
        except Exception:
            max_ads = 2
        count = max(0, min(count, max_ads))
        current = 0
        try:
            current = int(sess.get("ad_views") or 0)
        except Exception:
            current = 0
        if count > current:
            await db.update_verify_session(token, ad_views=count)
            current = count
        return web.json_response({"status": "ok", "ad_views": current})

    async def app_verify_ads(request: web.Request):
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        token = str(payload.get("token") or "").strip()
        try:
            ads = int(payload.get("ads") or 0)
        except Exception:
            ads = 0
        if not token:
            return web.json_response({"status": "error", "error": "missing token"}, status=400)
        sess = await db.get_verify_session(token)
        if not sess or sess.get("mode") != "ads":
            return web.json_response({"status": "error", "error": "session not found"}, status=404)
        try:
            settings = await db.get_settings()
            required = int(settings.get("ads_count", 2) or 2)
        except Exception:
            required = 2
        if ads < required:
            return web.json_response({"status": "error", "error": "not enough ads"}, status=400)
        first_verify = not sess.get("verified")
        await db.update_verify_session(token, verified=True)
        if first_verify:
            if sess.get("post_code"):
                await db.inc_verify_count(sess["post_code"])
            # Remember this verification — ads for THIS post unlock only this
            # post (the remembered post is one per user — it does not leak to
            # any other post).
            try:
                if sess.get("user_id") and sess.get("post_code"):
                    await db.set_user_verified(
                        sess["user_id"], sess["post_code"],
                        quality_filter=sess.get("quality_filter") or "",
                        mode="ads",
                    )
            except Exception:
                pass
        return web.json_response({"status": "ok"})

    async def app_stats(_request: web.Request):
        try:
            stats = await db.mini_app_stats()
            posts_count = await db.count_posts()
        except Exception:
            stats = {"views": 0, "conversions": 0}
            posts_count = 0
        return web.json_response({"views": stats["views"], "conversions": stats["conversions"], "posts": posts_count})

    app.router.add_get("/", health)
    app.router.add_get("/app", app_page)
    app.router.add_get("/api/app/posts", app_posts)
    app.router.add_get("/api/app/session", app_session)
    app.router.add_post("/api/app/view", app_view)
    app.router.add_post("/api/app/conversion", app_conversion)
    app.router.add_post("/api/app/verify-ads", app_verify_ads)
    app.router.add_post("/api/app/ads-progress", app_ads_progress)
    app.router.add_get("/api/app/stats", app_stats)
    app.router.add_get("/go/short/{token}", go_short)
    app.router.add_get("/cb/short/{token}", cb_short)
    app.router.add_get("/go/ads/{token}", go_ads)
    app.router.add_post("/cb/ads/{token}", cb_ads)
    app.router.add_post("/api/post", api_post)
    return app
