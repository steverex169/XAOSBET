#!/usr/bin/env python3
# -- coding: utf-8 --

import os, re, time, random, zipfile, logging, datetime, requests, hmac, hashlib, base64, uuid, json
import undetected_chromedriver as uc
from selenium.webdriver.common.action_chains import ActionChains
from selenium.common.exceptions import (
    TimeoutException, ElementClickInterceptedException,
    NoSuchElementException, StaleElementReferenceException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# ========= Verbosity / Printing =========
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()  # DEBUG/INFO/WARNING
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(message)s",
)

def log(*args, **kwargs):
    """Always-on console prints for step-by-step tracing."""
    print(*args, **kwargs, flush=True)

# ========= Telegram =========
SEND_TELEGRAM = True

TELEGRAM_BOT_TOKEN = '7204681006:AAFp2n06zwyd2LWwWkrt_RK8LRDZMGZP8gQ'
TELEGRAM_CHAT_IDS = ['1704264194', '6599431436','2119851963','1640323021','2029870082','1839790550' ]

CONFIG_PATH = "config.json"

def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        rules = cfg.get("rules", {})
        allowed = cfg.get("allowed_players_with_sports", {})

        # Normalize keys to lowercase for allowed players check
        allowed = {k.lower(): {v.lower() for v in vals} for k, vals in allowed.items()}

        return rules, allowed
    except Exception as e:
        logging.error(f"Failed to load config: {e}")
        return {}, {}

rules, allowed_players_with_sports = load_config()


def send_telegram_message(message: str):
    if not SEND_TELEGRAM or not message:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    chunks = [message[i:i+3500] for i in range(0, len(message), 3500)]
    for chat_id in TELEGRAM_CHAT_IDS:
        for part in chunks:
            try:
                requests.post(url, data={"chat_id": chat_id, "text": part}, timeout=10)
            except Exception as e:
                logging.warning(f"[TG] {chat_id}: {e}")

# ========= AOS Place Bet API (DRY RUN) =========
# PLACE_BETS    = True     # DRY RUN ONLY (no POST)
# ========= AOS Place Bet API =========
AOS_BASE_URL    = "http://72.52.240.29:9000/api/v1/bets/place"
AOS_PUBLIC_KEY  = "B144C74C-89FD-4767-9756-76034DB71D1F"
AOS_PRIVATE_KEY = "BD9FBD5A00A83203C64238227B3349EE"
AOS_PROFILE_ID  = 963
AOS_LIMIT       = 0            # 0 = market
AOS_POST_LIVE   = True        # <-- set True to actually POST (False = DRY RUN)


def _key_bytes(secret: str) -> bytes:
    return (secret or "").encode("utf-8")

def _fmt_line_for_sig(val) -> str:
    """Exact signature rule: 0.0 when zero, else compact %g."""
    try:
        x = float(val or 0.0)
    except Exception:
        x = 0.0
    return "0.0" if x == 0.0 else ("%g" % x)

def _fmt_line_payload(val):
    """Ensure payload line formatting matches the signed string."""
    try:
        x = float(val or 0.0)
        if abs(x) < 1e-9:
            return 0.0
        return float(("%g" % x))  # 👈 same format as signature
    except Exception:
        return 0.0

def _fmt_line_json(val):
    """Return an int for whole numbers; float for fractional (e.g. .5) to keep JSON and signature aligned."""
    try:
        x = float(val or 0.0)
        # if value is an exact whole number, send it as int so payload and signature both match
        if abs(x - round(x)) < 1e-9:
            return int(round(x))
        return float(("%g" % x))  # trims trailing zeros like 50.5 -> 50.5
    except Exception:
        return 0



def _fmt_price(odds_txt: str) -> int:
    """American price string -> int; supports 'Even'/'EV' as +100; normalizes unicode minus."""
    s = (odds_txt or "").strip()
    s_norm = s.replace("\u2212", "-").strip().lower()

    # Common booker variants for even money
    if s_norm in {"even", "ev", "ev.", "e"}:
        return 100

    # Phrases like "even money"
    if "even" in s_norm and not re.search(r"[+\-]?\d+", s_norm):
        return 100

    m = re.search(r"[+\-]?\d+", s_norm)
    if m:
        return int(m.group(0))

    raise ValueError(f"Bad price/odds: {odds_txt!r}")

def _infer_period(selection: str, sport: str) -> int:
    s = (selection or "").lower()
    if "first half" in s or "1h" in s or "1st half" in s: return 1
    if "second half" in s or "2h" in s or "2nd half" in s: return 2
    if "1st quarter" in s or re.search(r"\bq1\b", s): return 3
    if "2nd quarter" in s or re.search(r"\bq2\b", s): return 4
    if "3rd quarter" in s or re.search(r"\bq3\b", s): return 5
    if "4th quarter" in s or re.search(r"\bq4\b", s): return 6
    if "first 5" in s or "1st 5" in s or "1st five" in s or ("innings" in s and "5" in s): return 1
    return 0

def _is_top_team(rot: int) -> bool:
    return (rot % 2) == 1

def _infer_side(selection: str, ou: str, is_top: bool) -> int:
    s = (selection or "").lower()
    if "spread" in s:  return 1 if is_top else -1
    if "money line" in s or "moneyline" in s or re.search(r"\bml\b", s): return 3 if is_top else -3
    if "total" in s and "team" not in s:
        if (ou or "").upper().startswith("O"): return 2
        if (ou or "").upper().startswith("U"): return -2
        raise ValueError(f"Missing O/U for totals selection: selection={selection!r}")
    if "team total" in s:
        if is_top:  return 5 if (ou or "").upper().startswith("O") else -5
        else:       return 6 if (ou or "").upper().startswith("O") else -6
    if "draw" in s: return 4
    return 3 if is_top else -3

def _pretty(obj) -> str:
    try:
        return json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True)
    except Exception:
        return str(obj)

from collections import OrderedDict


def place_aos_bet(rot, selection, sport, ou, pts_val, odds_txt, player="", scheduled=""):
    """
    Build payload + signature and place the bet via AOS API.
    Includes:
      - Universal skip for all 2nd-half bets
      - Skip if local time is inside 1-hour window before game time
      - Global 0.5-point line move + 30c price shading for all allowed players
      - sms121 fully removed/disabled
    """
    try:
        # ======================================================
        # UNIVERSAL SKIP → ALL 2ND HALF BETS
        # ======================================================
        sel_lower = (selection or "").lower()
        if "second half" in sel_lower or "2h" in sel_lower or "2nd half" in sel_lower:
            print("[GLOBAL] Skipping 2H bet (universal rule)")
            return {
                "ok": True,
                "status": "SKIPPED_2H",
                "detail": {"reason": "universal skip for 2H"}
            }

        # ======================================================
        # TIME-BASED SKIP → Must be ≥ 1 hour before game time
        # ======================================================
        try:
            if scheduled and "N/A" not in scheduled:
                # Example format from site: "Nov 11, 2025 11:12 PM"
                game_dt = datetime.datetime.strptime(scheduled, "%b %d, %Y %I:%M %p")
                now_dt = datetime.datetime.now()
                cutoff = game_dt - datetime.timedelta(hours=1)

                if now_dt >= cutoff:
                    print(
                        f"[TIME SKIP] Local={now_dt} Game={game_dt} → inside 1-hour window → SKIPPED"
                    )
                    return {
                        "ok": True,
                        "status": "SKIPPED_TIME",
                        "detail": {
                            "reason": "Less than 1 hour before game start",
                            "local_time": now_dt.strftime("%Y-%m-%d %H:%M"),
                            "game_time": game_dt.strftime("%Y-%m-%d %H:%M"),
                        }
                    }
        except Exception as e:
            print(f"[TIME CHECK ERROR] {e}")

        # ---- Infer fields ----
        period = _infer_period(selection, sport)
        is_top = _is_top_team(rot)
        side = _infer_side(selection, ou, is_top)

        # Extract base values
        line_val = 0.0 if side in (3, -3, 4) else float(pts_val or 0.0)
        price = _fmt_price(odds_txt)

        orig_price = price
        orig_line = line_val

        # Normalize
        pl = (player or "").strip().casefold()
        sp = (sport or "").strip().casefold()

        # ======================================================
        # GLOBAL RULES (sms121 removed completely)
        # ======================================================
        adjust_val = 30  # default shading

        if pl in rules:
            for sport_name, val in rules[pl].items():
                sport_key = sport_name.strip().casefold()
                if sport_key == sp or sport_key in sp or sp in sport_key:
                    adjust_val = val
                    break
            if "ALL" in [k.upper() for k in rules[pl].keys()]:
                adjust_val = rules[pl]["ALL"]

        # === Price shading ===
        if price <= -100:
            price -= adjust_val
        elif price >= 100:
            price -= adjust_val

        # === Global 0.5 line rule ===
        if abs(line_val) < 1e-9:
            pass  # ML/draw → no movement
        else:
            if (ou or "").upper() == "O":
                line_val += 0.5
            elif (ou or "").upper() == "U":
                line_val -= 0.5
            else:
                line_val -= 0.5  # non-OU → toward pick

        # ======================================================
        # SIGNATURE + PAYLOAD
        # ======================================================
        signed_string = (
            f"{rot}{AOS_PROFILE_ID}{AOS_LIMIT}{period}{side}"
            f"{_fmt_line_for_sig(line_val)}{price}"
        )

        digest = hmac.new(
            _key_bytes(AOS_PRIVATE_KEY),
            signed_string.encode("utf-8"),
            hashlib.sha256
        ).digest()

        sig_b64 = base64.b64encode(digest).decode("utf-8")

        payload = OrderedDict([
            ("rot", int(rot)),
            ("profile", int(AOS_PROFILE_ID)),
            ("limit", int(AOS_LIMIT)),
            ("period", int(period)),
            ("side", int(side)),
            ("line", _fmt_line_json(line_val)),
            ("price", int(price)),
        ])

        req_id = str(uuid.uuid4())
        url = f"{AOS_BASE_URL}/{req_id}"
        headers = {
            "Content-Type": "application/json;charset=utf-8",
            "X-AUTH": f"key={AOS_PUBLIC_KEY},hash={sig_b64}",
        }

        # Console
        print("=== LIVE ===" if AOS_POST_LIVE else "=== DRY RUN ===")
        print("URL:", url)
        print("Signed:", signed_string)
        print("Payload:", json.dumps(payload, indent=2))
        print(f"[AOS] Player={player} | Price {orig_price}→{price} | Line {orig_line}→{payload['line']}")

        # ======================================================
        # LIVE POST
        # ======================================================
        if AOS_POST_LIVE:
            resp = requests.post(url, headers=headers, json=payload, timeout=10)
            print(f"[AOS] → {resp.status_code}: {resp.text[:200]}")
            send_telegram_message(
                f"[AOS LIVE] rot={rot} price {orig_price}->{price} line {orig_line}->{payload['line']}"
            )
            return {
                "ok": resp.ok,
                "status": resp.status_code,
                "detail": {"req_id": req_id, "text": resp.text}
            }

        # DRY RUN RETURN
        return {
            "ok": True,
            "status": "DRY_RUN",
            "detail": {"req_id": req_id, "payload": payload, "signed": signed_string}
        }

    except Exception as e:
        send_telegram_message(f"[AOS ERROR] {e}")
        logging.exception("place_aos_bet error")
        return {"ok": False, "status": "ERROR", "detail": str(e)}



# ========= Dedupe & optional filters =========
FILTER_BY_ALLOWED = True
scraped_tickets: set[str] = set()

allowed_players_with_sports = {
    "wsp026": {
        "football - fcs",
        "basketball - ncaa",
        "basketball - ncaa - added / extra"
    },

    "wsp014": {
        "basketball - ncaa",
        "football - fcs"
    },

    "brd009": {
        "all"
    },

    "pir737": {
        "basketball - ncaa"
    },

    "wsp058": {
        "basketball - ncaa"
    },

    "pir695": {
        "basketball - ncaa"
    },

    # ⭐ NEW PLAYERS YOU ADDED EARLIER
    "wsp025": {
        "basketball - ncaa",
        "basketball - nba"
    },

    "pir743": {
        "basketball - ncaa",
        "basketball - nba"
    },

    # ⭐ NEW CBB PLAYERS YOU ADDED NOW
    "pir632": {
        "basketball - ncaa"
    },

    "rtb101": {
        "basketball - ncaa"
    },
}


allowed_players_with_sports = {k.lower(): {v.lower() for v in vals} for k, vals in allowed_players_with_sports.items()}



# ========= Browser / proxy =========
def human_delay(lo: float, hi: float): time.sleep(random.uniform(lo, hi))

def create_proxy_extension(proxy_host, proxy_port, username, password, plugin_file="proxy_auth_plugin.zip"):
    manifest_json = """
    {"version":"1.0.0","manifest_version":2,"name":"Chrome Proxy",
     "permissions":["proxy","tabs","unlimitedStorage","storage","<all_urls>","webRequest","webRequestBlocking"],
     "background":{"scripts":["background.js"]},"minimum_chrome_version":"22.0.0"}"""
    background_js = f"""
    var config={{mode:"fixed_servers",rules:{{singleProxy:{{scheme:"http",host:"{proxy_host}",port:parseInt({proxy_port})}},bypassList:["localhost"]}}}};
    chrome.proxy.settings.set({{value:config,scope:"regular"}},function(){{}});
    function cb(d){{return{{authCredentials:{{username:"{username}",password:"{password}"}}}}}}
    chrome.webRequest.onAuthRequired.addListener(cb,{{urls:["<all_urls"]}},["blocking"]);
    """
    with zipfile.ZipFile(plugin_file,"w") as zp:
        zp.writestr("manifest.json", manifest_json)
        zp.writestr("background.js", background_js)
    return os.path.abspath(plugin_file)

def launch_driver_with_proxy():
    log("[BROWSER] launching Chrome with proxy…")
    proxy = {
        "host":"geo.iproyal.com", "port":"11203",
        "username":"jbg953Ex5efbFWOi",
        "password":"sEtTrh7kMRPvYD5D_country-us_city-siouxfalls"
    }
    ext = create_proxy_extension(proxy["host"], proxy["port"], proxy["username"], proxy["password"])
    options = uc.ChromeOptions()
    options.add_argument(r"--user-data-dir=C:\Users\Administrator\AppData\Local\Google\Chrome\User Data\Default")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-infobars")
    options.add_argument("--start-maximized")
    options.add_extension(ext)
    driver = uc.Chrome(options=options)
    driver.implicitly_wait(10)
    log("[BROWSER] Chrome ready")
    return driver

# ========= Site login & prep =========
def login_and_navigate(driver) -> bool:
    try:
        log("[NAV] opening login page…")
        driver.get("https://betwar.com/Logins/039/sites/betwar/index.aspx")
        human_delay(1,2)
        access = driver.find_element(By.CSS_SELECTOR, "#txtAccessOfCode")
        access.click();  log("[NAV] typing access code")
        for ch in "spades": access.send_keys(ch); human_delay(0.06,0.18)
        pwd = driver.find_element(By.CSS_SELECTOR, "#txtAccessOfPassword")
        pwd.click();  log("[NAV] typing password")
        for ch in "PS17$": pwd.send_keys(ch); human_delay(0.06,0.18)
        btn = driver.find_element(By.XPATH, "//input[@type='submit']")
        log("[NAV] submitting login form")
        driver.execute_script("arguments[0].scrollIntoView(true);", btn)
        ActionChains(driver).move_to_element_with_offset(btn, random.uniform(-4,4), random.uniform(-4,4)).perform()
        human_delay(0.3,0.7); btn.click()
        human_delay(4,6)

        log("[NAV] navigating to Monitor2.aspx")
        driver.get("https://betwar.com/Agent/Monitor2.aspx")
        human_delay(2,4)

        # --- your requested scroll + checkbox uncheck block ---
        log("[NAV] simulating reading scrolls before unchecking boxes…")
        for _ in range(random.randint(1, 3)):
            scroll_amt = random.randint(100, 400)
            driver.execute_script(f"window.scrollBy(0, {scroll_amt});")
            human_delay(0.3, 1.0)
            driver.execute_script(f"window.scrollBy(0, -{scroll_amt});")
            human_delay(0.3, 1.0)

        checkbox_xpaths = [
            "/html/body/div[2]/form/div[3]/div/div[1]/div[1]/div/div/div/div[2]/label/span",  # Parlays
            "/html/body/div[2]/form/div[3]/div/div[1]/div[1]/div/div/div/div[3]/label/span",  # Reverses
            "/html/body/div[2]/form/div[3]/div/div[1]/div[1]/div/div/div/div[4]/label/span",  # Teasers
            "/html/body/div[2]/form/div[3]/div/div[1]/div[1]/div/div/div/div[5]/label/span",  # If-Bets
        ]

        log("[NAV] unchecking requested bet-type boxes…")
        for i, xpath in enumerate(checkbox_xpaths, start=1):
            try:
                checkbox = driver.find_element(By.XPATH, xpath)
                driver.execute_script("arguments[0].scrollIntoView({block:'center'});", checkbox)
                human_delay(0.3, 0.7)
                actions = ActionChains(driver)
                x_offset = random.uniform(-5, 5)
                y_offset = random.uniform(-5, 5)
                actions.move_to_element_with_offset(checkbox, x_offset, y_offset).perform()
                human_delay(0.4, 0.9)
                checkbox.click()
                log(f"[NAV] unchecked checkbox {i}/{len(checkbox_xpaths)} at {xpath}")
                human_delay(0.4, 0.9)
            except Exception as e:
                log(f"[NAV] error unchecking checkbox at {xpath}: {e}")

        log("[NAV] all specified checkboxes processed (unchecked if checked).")
        # --- end checkbox block ---

        log("[NAV] ready on monitor page")
        return True
    except Exception as e:
        logging.error(f"login/navigation: {e}")
        return False

# ========= Helpers =========
def _expand_and_get_row_detail(driver, row, team_info, ticket_number, timeout=6):
    detail_xpath = f".//div[contains(@class,'wager-side-description') and @id='{ticket_number}-1']"
    detail_div = row.find_element(By.XPATH, detail_xpath)
    def visible():
        cls = detail_div.get_attribute("class") or ""
        return ("Invisible" not in cls) and detail_div.is_displayed()
    if "Invisible" in (detail_div.get_attribute("class") or "") or not detail_div.is_displayed():
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", team_info)
        try: team_info.click()
        except Exception: driver.execute_script("arguments[0].click();", team_info)
        WebDriverWait(driver, timeout).until(lambda d: visible())
    time.sleep(0.15)
    return detail_div

def _convert_points(txt: str | None):
    if not txt: return None
    try:
        s = str(txt).strip()
        if not s: return None
        if "½" in s: return float(s.replace("½",".5"))
        return float(s.replace("+",""))
    except Exception:
        return None

# ========= Scraper core =========
FILTER_BY_ALLOWED = True

def scrape_table_once(driver):
    rows = driver.find_elements(By.CSS_SELECTOR, "tr.wager-detail-info")
    total_rows = len(rows)
    if total_rows == 0:
        return

    for idx, row in enumerate(rows):
        try:
            cust_td = row.find_element(By.CSS_SELECTOR, "td.LineCellMonitorFirstRow.d-none.d-xl-table-cell")
            header = cust_td.text.strip()
            m = re.search(r"\((\d+)\)", header)
            ticket = m.group(1) if m else "N/A"
            player = header.split("(")[0].strip().split()[0] if header else "N/A"

            # Dedupe
            # Dedupe check
            if ticket in scraped_tickets:
                continue
            scraped_tickets.add(ticket)  # ✅ mark ticket before any skip rules

            mid_td = row.find_elements(By.CSS_SELECTOR, "td.LineCellMonitorFirstRow")[1]
            team_info = mid_td.find_element(By.CSS_SELECTOR, "div.DivDetailTicketShort")
            rotation = team_info.find_element(By.CSS_SELECTOR, "font.TeamRotationTicket").text.strip()
            teams = team_info.find_element(By.CSS_SELECTOR, "font.TeamNameTicket").text.strip()
            odds = team_info.find_element(By.CSS_SELECTOR, "font.OddsTicket").text.strip()
            pts_text = team_info.find_element(By.CSS_SELECTOR, "font.PointsTicket").text.strip()
            ou = "N/A"
            for tgt in team_info.find_elements(By.CSS_SELECTOR, "font.TargetTicket"):
                t = tgt.text.strip().lower()
                if t in ("o", "u"):
                    ou = t.upper()
                    break
            pts_val = _convert_points(pts_text)

            tds = row.find_elements(By.CSS_SELECTOR, "td.LineCellMonitorFirstRow")
            risk_win = tds[2].text.strip() if len(tds) > 2 else "N/A"
            taken = tds[3].text.strip() if len(tds) > 3 else "N/A"

            # ✅ Skip wagers that are "ATW" (Already Taken Wager)
            if taken.strip().upper() == "ATW":
                logging.info(f"[SKIP] ATW wager skipped for player {player}, ticket {ticket}")
                continue

            details = _expand_and_get_row_detail(driver, row, team_info, ticket, timeout=6)
            def safe(sel):
                try: return details.find_element(By.CSS_SELECTOR, sel).text.strip()
                except NoSuchElementException: return "N/A"
            sport      = safe("#sportleague-value")
            selection  = safe("#selection-value")
            accepted   = safe("#acceptedDateTime-value")
            scheduled  = safe("#scheduledDateTime-value")

            # OU fallback
            if ou == "N/A":
                low_sel = (selection or "").lower()
                if " over" in low_sel or low_sel.startswith("over"): ou = "O"
                elif " under" in low_sel or low_sel.startswith("under"): ou = "U"

            # Filter allowed
            if FILTER_BY_ALLOWED:
                allowed_sports = allowed_players_with_sports.get(player.lower())
                if not allowed_sports or sport.lower() not in allowed_sports:
                    continue

            # Mark new ticket
            scraped_tickets.add(ticket)

            # ======== Clean, readable, single-message summary ========
            msg = (
                f"🎯 New Bet Detected\n"
                f"Player: {player}\n"
                f"Sport: {sport}\n"
                f"Teams: {teams}\n"
                f"Selection: {selection}\n"
                f"Rotation #: {rotation}\n"
                f"Line: {pts_text} ({pts_val}) | OU: {ou}\n"
                f"Odds: {odds}\n"
                f"Accepted: {accepted}\n"
                f"Scheduled: {scheduled}\n"
                f"────────────────────────────"
            )

            print("\n" + msg)  # console
            send_telegram_message(msg)  # telegram

            # ======== AOS PLACE BET ========
            try:
                rot_int = int(re.search(r"\d+", rotation).group(0))
                resp = place_aos_bet(
                    rot=rot_int,
                    selection=selection,
                    sport=sport,
                    ou=ou,
                    pts_val=pts_val,
                    odds_txt=odds,
                    player=player,
                    scheduled=scheduled,  # NEW
                )


                print(f"✅ [AOS] Status: {resp.get('status')} | ReqID: {resp.get('detail', {}).get('req_id')}")
            except Exception as e:
                print(f"⚠️ [AOS ERROR] {e}")

        except Exception as e:
            logging.warning(f"[SCRAPE] row {idx+1} error: {e}")


def continuous_scrape_with_reconnect(driver):
    # reload config every 30 seconds
    if tick % 30 == 0:
        rules, allowed_players_with_sports = load_config()

    last_reconnect = datetime.datetime.now()
    interval = datetime.timedelta(minutes=15)
    tick = 0
    while True:
        try:
            tick += 1
            now = datetime.datetime.now()
            if now - last_reconnect >= interval:
                # log("[LOOP] reconnecting Chrome session…")
                try: driver.quit()
                except Exception: pass
                driver = launch_driver_with_proxy()
                if not login_and_navigate(driver):
                    logging.error("Re-login failed after reconnect."); break
                last_reconnect = now
            # log(f"[LOOP] tick={tick} scraping…")
            scrape_table_once(driver)
            time.sleep(0.8)
        except Exception as e:
            # logging.error(f"[LOOP] error: {e}")
            # log("[LOOP] restarting Chrome after error…")
            try: driver.quit()
            except Exception: pass
            driver = launch_driver_with_proxy()
            if not login_and_navigate(driver):
                logging.critical("Re-login failed after error; exiting."); break
            last_reconnect = datetime.datetime.now()

# ========= Entrypoint =========
def main():
    driver = None
    try:
        driver = launch_driver_with_proxy()
        if not login_and_navigate(driver):
            logging.error("Login failed."); return
        continuous_scrape_with_reconnect(driver)
    finally:
        if driver:
            try: driver.quit()
            except Exception: pass
def launch_bot(stop_flag_ref):
    """
    stop_flag_ref is a dict: {"stop": False}
    The bot loop should periodically check stop_flag_ref["stop"]
    """
    driver = None
    try:
        # Launch your browser or bot setup
        driver = launch_driver_with_proxy()
        if not login_and_navigate(driver):
            print("Login failed, exiting bot.")
            return

        tick = 0
        while not stop_flag_ref.get("stop", False):
            tick += 1
            scrape_table_once(driver)  # Your scraping logic
            time.sleep(0.8)

        print("Stop flag detected. Exiting bot…")

    except Exception as e:
        print(f"[BOT ERROR] {e}")
    finally:
        if driver:
            try: driver.quit()
            except Exception: pass
        print("Bot stopped gracefully.")


if __name__ == "__main__":
    main()
