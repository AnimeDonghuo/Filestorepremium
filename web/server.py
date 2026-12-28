import time
from aiohttp import web
from database import db
from utils.helpers import shorten_url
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


def create_web_app(bot_username_getter) -> web.Application:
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
        if first_verify and sess.get("post_code"):
            await db.inc_verify_count(sess["post_code"])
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
        body = (
            f"<div class='badge'>Ad {next_step} of {total_ads}</div>"
            f"<h1>Watch Sponsor Ad #{next_step}</h1>"
            "<p>Tap <b>Open Ad</b>. The sponsor page opens automatically — keep it open for a few seconds, "
            "then the continue button appears.</p>"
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
        new_step = min(total_ads, sess.get("ad_step", 0) + 1)
        verified = new_step >= total_ads
        first_verify = verified and not sess.get("verified")
        await db.update_verify_session(token, ad_step=new_step, verified=verified)
        if first_verify and sess.get("post_code"):
            await db.inc_verify_count(sess["post_code"])
        raise web.HTTPFound(f"/go/ads/{token}")

    app.router.add_get("/", health)
    app.router.add_get("/go/short/{token}", go_short)
    app.router.add_get("/cb/short/{token}", cb_short)
    app.router.add_get("/go/ads/{token}", go_ads)
    app.router.add_post("/cb/ads/{token}", cb_ads)
    return app
