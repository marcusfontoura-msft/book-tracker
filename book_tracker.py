#!/usr/bin/env python3
"""
Daily Amazon book rank & review tracker for Marcus Fontoura.
Fetches Kindle / Hardcover / Paperback rank and review count for each book,
then sends a formatted HTML email summary.

First-time setup
----------------
1. Enable 2-Step Verification on your Google account (required for App Passwords).
2. Create an App Password: myaccount.google.com → Security → App Passwords
   (search for "App Passwords" if you don't see it directly).
3. Set the environment variable before running:
       export GMAIL_APP_PASSWORD="xxxx xxxx xxxx xxxx"
   Or paste it directly into GMAIL_APP_PASSWORD below (less secure).
4. Run once to test:
       python3 ~/book_tracker.py
5. Add to crontab to run daily at 8 AM:
       crontab -e
   Paste this line:
       0 8 * * * GMAIL_APP_PASSWORD="xxxx xxxx xxxx xxxx" /usr/bin/python3 /Users/marcusfontoura/book_tracker.py >> /Users/marcusfontoura/book_tracker.log 2>&1

ASIN verification
-----------------
Run with --show-urls to print all Amazon URLs before fetching, so you can
verify each ASIN points to the correct edition in your browser.
"""

import argparse
import os
import re
import random
import smtplib
import sys
import time
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests
from bs4 import BeautifulSoup

# ── Configuration ─────────────────────────────────────────────────────────────

GMAIL_USER         = "marcusfontoura@gmail.com"
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "")
TO_EMAIL           = "marcusfontoura@gmail.com"

# ASINs verified from Amazon search results — run with --show-urls to confirm.
# "A Platform Mindset" has two editions on Amazon; both are tracked below.
BOOKS = [
    {
        "title":  "A Platform Mindset: Building a Culture of Collaboration",
        "domain": "amazon.com",
        "formats": {
            "Kindle":    "B0DTFNMP15",
            "Hardcover": "B0DSY849P8",
            "Paperback": None,           # update if a paperback ASIN exists
        },
    },
    {
        "title":  "A Platform Mindset: My Lessons from Developer to CTO",
        "domain": "amazon.com",
        "formats": {
            "Kindle":    "B0FNDN96N2",
            "Hardcover": None,
            "Paperback": "B0FLQHC3TX",
        },
    },
    {
        "title":  "Human Agency in a Digital World",
        "domain": "amazon.com",
        "formats": {
            "Kindle":    "B0FTF3T7XZ",
            "Hardcover": "B0FRSS9J5G",
            "Paperback": "B0FST2VVBH",
        },
    },
    {
        "title":  "Tecnologia Intencional",
        "domain": "amazon.com.br",
        "formats": {
            "Kindle":    "B0D7QQZ8GK",
            "Hardcover": None,
            "Paperback": "6550475147",
        },
    },
]

USER_AGENTS = [
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
     "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) "
     "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
     "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"),
]

def make_headers():
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept-Language": "en-US,en;q=0.9,pt;q=0.8",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Cache-Control": "no-cache",
        "DNT": "1",
        "Upgrade-Insecure-Requests": "1",
    }

# ── Scraping ──────────────────────────────────────────────────────────────────

def fetch_page(domain: str, asin: str, session: requests.Session):
    url = f"https://www.{domain}/dp/{asin}"
    try:
        r = session.get(url, headers=make_headers(), timeout=20)
        r.raise_for_status()
        if "captcha" in r.text.lower() or "robot" in r.text.lower():
            print(f"  [warn] {asin}: CAPTCHA detected", file=sys.stderr)
            return None
        return r.text
    except Exception as e:
        print(f"  [warn] {asin} on {domain}: {e}", file=sys.stderr)
        return None


def extract_rank(soup: BeautifulSoup) -> str:
    """Return the primary best-sellers rank string, e.g. '#1,234'."""
    # Strategy 1: product details table rows
    for row in soup.select("tr"):
        cells = row.find_all(["th", "td"])
        texts = [c.get_text(" ", strip=True) for c in cells]
        for i, t in enumerate(texts):
            if "Best Sellers Rank" in t or "Mais Vendidos" in t:
                remaining = " ".join(texts[i:])
                m = re.search(r'#([\d,.]+)', remaining)
                if m:
                    return f"#{m.group(1)}"
    # Strategy 2: detail bullets (newer Amazon layout)
    for el in soup.select("li span.a-list-item, #detailBullets_feature_div span"):
        text = el.get_text(" ", strip=True)
        if "Best Sellers Rank" in text or "Mais Vendidos" in text:
            m = re.search(r'#([\d,.]+)', text)
            if m:
                return f"#{m.group(1)}"
    # Strategy 3: any element with rank-like text
    for el in soup.find_all(string=re.compile(r'Best Sellers Rank|Mais Vendidos')):
        parent = el.parent
        text = parent.get_text(" ", strip=True) if parent else ""
        m = re.search(r'#([\d,.]+)', text)
        if m:
            return f"#{m.group(1)}"
    return "N/A"


def extract_reviews(soup: BeautifulSoup) -> tuple[str, str]:
    """Return (star_rating, review_count), e.g. ('4.5', '1,234')."""
    rating = "N/A"
    count  = "N/A"

    # Rating
    for sel in [
        "span[data-hook='rating-out-of-text']",
        "#acrPopover",
        "span.reviewCountTextLinkedHistogram",
        "i[data-hook='average-star-rating'] span",
    ]:
        el = soup.select_one(sel)
        if el:
            m = re.search(r'(\d+[.,]\d*)', el.get_text())
            if m:
                rating = m.group(1).replace(",", ".")
                break

    # Count
    for sel in [
        "span[data-hook='total-review-count']",
        "#acrCustomerReviewText",
        "span[data-hook='total-review-count'] span",
    ]:
        el = soup.select_one(sel)
        if el:
            m = re.search(r'([\d,\.]+)', el.get_text())
            if m:
                count = m.group(1)
                break

    return rating, count


def get_all_data() -> list[dict]:
    results = []
    session = requests.Session()
    # Warm up the session with a non-book page first
    try:
        session.get("https://www.amazon.com", headers=make_headers(), timeout=10)
        time.sleep(random.uniform(3.0, 5.0))
    except Exception:
        pass

    for book in BOOKS:
        book_result = {"title": book["title"], "domain": book["domain"], "formats": {}}
        for fmt, asin in book["formats"].items():
            if asin is None:
                book_result["formats"][fmt] = None
                continue
            time.sleep(random.uniform(8.0, 14.0))  # longer delay to avoid rate-limits
            url = f"https://www.{book['domain']}/dp/{asin}"
            print(f"  Fetching {book['title'][:40]}… [{fmt}]")
            html = fetch_page(book["domain"], asin, session)
            if html:
                soup = BeautifulSoup(html, "html.parser")
                rank          = extract_rank(soup)
                rating, count = extract_reviews(soup)
            else:
                rank, rating, count = "error", "error", "error"
            book_result["formats"][fmt] = {
                "rank": rank, "rating": rating, "reviews": count, "url": url,
            }
        results.append(book_result)
    return results


# ── Email formatting ──────────────────────────────────────────────────────────

FORMAT_ICON = {"Kindle": "📱", "Hardcover": "📕", "Paperback": "📄"}

def build_html(data: list[dict], date_str: str) -> str:
    rows = ""
    for book in data:
        # Only show formats with a valid rank (skip error / N/A rows)
        active_formats = {
            k: v for k, v in book["formats"].items()
            if v is not None and v["rank"] not in ("N/A", "error")
        }
        if not active_formats:
            continue
        n = len(active_formats)
        first = True
        for fmt, info in active_formats.items():
            rank_cell = (
                f'<a href="{info["url"]}" style="color:#2563eb;text-decoration:none;">'
                f'{info["rank"]}</a>'
            )
            rows += f"""
            <tr>
              {'<td rowspan="' + str(n) + '" style="font-weight:600;vertical-align:middle;'
               'padding:10px 14px;border-bottom:1px solid #e5e7eb;font-size:13px;">'
               + book["title"] + '<br><span style="font-size:11px;color:#9ca3af;font-weight:400;">'
               + book["domain"] + '</span></td>' if first else ''}
              <td style="padding:8px 14px;border-bottom:1px solid #e5e7eb;white-space:nowrap;">
                {FORMAT_ICON.get(fmt, '')} {fmt}
              </td>
              <td style="padding:8px 14px;border-bottom:1px solid #e5e7eb;font-family:monospace;font-size:13px;">
                {rank_cell}
              </td>
              <td style="padding:8px 14px;border-bottom:1px solid #e5e7eb;text-align:center;">
                {info["rating"]} {'★' if info['rating'] not in ('N/A','error') else ''}
              </td>
              <td style="padding:8px 14px;border-bottom:1px solid #e5e7eb;text-align:right;">
                {info["reviews"]}
              </td>
            </tr>"""
            first = False

    body = f"""<!DOCTYPE html>
<html><body style="font-family:system-ui,sans-serif;background:#f9fafb;padding:24px;color:#111827;margin:0;">
  <div style="max-width:700px;margin:auto;background:white;border-radius:12px;
              overflow:hidden;box-shadow:0 1px 6px rgba(0,0,0,0.1);">
    <div style="background:#1e3a5f;padding:20px 24px;">
      <h2 style="margin:0;color:white;font-size:18px;">📚 Daily Book Tracker</h2>
      <p style="margin:6px 0 0;color:#93c5fd;font-size:13px;">{date_str}</p>
    </div>"""

    if not rows:
        body += """
    <p style="padding:24px;color:#b45309;font-size:14px;margin:0;background:#fffbeb;border-left:4px solid #f59e0b;">
      ⚠️ Amazon returned CAPTCHAs for all requests today — likely a temporary rate-limit.
      No data to show. The script will retry automatically tomorrow.
    </p>"""
    else:
        body += f"""
    <table style="width:100%;border-collapse:collapse;font-size:14px;">
      <thead>
        <tr style="background:#f3f4f6;text-align:left;">
          <th style="padding:10px 14px;color:#6b7280;font-weight:600;">Book</th>
          <th style="padding:10px 14px;color:#6b7280;font-weight:600;">Format</th>
          <th style="padding:10px 14px;color:#6b7280;font-weight:600;">BSR Rank</th>
          <th style="padding:10px 14px;color:#6b7280;font-weight:600;text-align:center;">Rating</th>
          <th style="padding:10px 14px;color:#6b7280;font-weight:600;text-align:right;">Reviews</th>
        </tr>
      </thead>
      <tbody>{rows}</tbody>
    </table>
    <p style="padding:16px 24px;color:#9ca3af;font-size:12px;margin:0;border-top:1px solid #f3f4f6;">
      BSR = Amazon Best Sellers Rank (lower is better). Rank cells link to the product page.
    </p>"""

    body += "\n  </div>\n</body></html>"
    return body


# ── Email sending ─────────────────────────────────────────────────────────────

def send_email(html_body: str, date_str: str) -> None:
    if not GMAIL_APP_PASSWORD:
        print("\nGMAIL_APP_PASSWORD not set.")
        print("Set it with:  export GMAIL_APP_PASSWORD='xxxx xxxx xxxx xxxx'")
        print("Then re-run the script. Printing report to stdout instead:\n")
        print(html_body)
        return

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"📚 Book Tracker — {date_str}"
    msg["From"]    = GMAIL_USER
    msg["To"]      = TO_EMAIL
    msg.attach(MIMEText(html_body, "html"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as srv:
        srv.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        srv.sendmail(GMAIL_USER, TO_EMAIL, msg.as_string())
    print(f"✓ Email sent to {TO_EMAIL}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Fetch Amazon book stats and email a summary.")
    parser.add_argument("--show-urls", action="store_true",
                        help="Print all Amazon URLs and exit (for ASIN verification).")
    parser.add_argument("--no-email", action="store_true",
                        help="Print the HTML report to stdout instead of emailing.")
    args = parser.parse_args()

    if args.show_urls:
        for book in BOOKS:
            print(f"\n{book['title']}")
            for fmt, asin in book["formats"].items():
                if asin:
                    print(f"  {fmt:12s} https://www.{book['domain']}/dp/{asin}")
                else:
                    print(f"  {fmt:12s} (no ASIN — format not available)")
        return

    date_str = datetime.now().strftime("%A, %B %d %Y  %H:%M")
    print(f"[{datetime.now().isoformat()}] Starting book tracker…")
    data = get_all_data()
    html = build_html(data, date_str)

    if args.no_email:
        print(html)
    else:
        send_email(html, date_str)

    print("Done.")


if __name__ == "__main__":
    main()
