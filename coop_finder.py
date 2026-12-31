"""Find electrical engineering co-op postings near Burnaby.

Setup (Python 3.10+):  pip install -U python-jobspy
Run:                   python coop_finder.py
Then open jobs.html in your browser.
"""
import html
import random
import re
import time
import webbrowser
from datetime import date
from pathlib import Path

import pandas as pd
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from jobspy import scrape_jobs

SITES = ["linkedin", "indeed"]
LOCATION = "Burnaby, BC, Canada"
MILES = 19  # about 30 km
SEARCHES = [
    f"{field} {kind}"
    for field in ["electrical engineering", "electronics", "hardware", "firmware", "embedded systems",
                  "controls automation", "power systems", "PCB design", "RF engineering", "test engineering",
                  "instrumentation", "robotics", "mechatronics", "engineering"]
    for kind in ["co-op", "intern"]
] + ["electrical engineering student summer 2027", "electrical designer student", "EIT student electrical"]
LINKEDIN_PER_RUN = 31  # all phrases; lower this if LinkedIn keeps returning 429

# Backup distance check, because job boards can return far-away results
CITIES = ["burnaby", "vancouver", "richmond", "new westminster", "coquitlam",
          "port moody", "surrey", "delta", "pitt meadows"]
STUDENT = r"\b(?:co-?op|intern|internship|student)\b"
ELECTRICAL = r"electrical|electronic|hardware|power system|controls|automation|firmware|embedded|instrumentation|mechatronic|robotic|\bRF\b|\bPCB\b"
CSV = Path("jobs.csv")
PAGE = Path("jobs.html")


def search():
    found = []
    linkedin_terms = random.sample(SEARCHES, min(LINKEDIN_PER_RUN, len(SEARCHES)))
    for number, term in enumerate(SEARCHES, 1):
        print(f"--- search {number} of {len(SEARCHES)}")
        for site in SITES:
            if site == "linkedin" and term not in linkedin_terms:
                continue
            try:
                df = scrape_jobs(
                    site_name=[site], search_term=term, location=LOCATION,
                    distance=MILES, results_wanted=25, country_indeed="Canada",
                    # no per-job description requests on LinkedIn: they caused the 429 blocks
                )
                print(f"{site}: {len(df)} results for '{term}'")
                if len(df):
                    found.append(df)
            except Exception as error:
                print(f"{site} failed for '{term}': {error}")
        time.sleep(20 if term in linkedin_terms else 5)  # pause between searches so the sites are less likely to block
    found += company_sites()
    return pd.concat(found, ignore_index=True) if found else pd.DataFrame()


def company_sites():
    """Read careers pages listed in companies.txt, one per line: Company name | URL"""
    listing = Path(__file__).with_name("companies.txt")
    if not listing.exists():
        listing.write_text("# Company name | careers page URL\n", encoding="utf-8")
    frames = []
    for line in listing.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("#") or "|" not in line:
            continue
        company, url = [x.strip() for x in line.split("|", 1)]
        try:
            page = requests.get(url, timeout=20, headers={"User-Agent": "coop-finder (personal job search)"})
            page.raise_for_status()
        except requests.RequestException as error:
            print(f"{company} failed: {error}")
            continue
        rows = [{"title": a.get_text(" ", strip=True), "company": company, "site": "company site",
                 "location": "Vancouver area? check posting", "job_url": urljoin(url, a["href"])}
                for a in BeautifulSoup(page.text, "html.parser").find_all("a", href=True)
                if re.search(STUDENT, a.get_text(" "), re.I)]
        print(f"{company}: {len(rows)} student links")
        if rows:
            frames.append(pd.DataFrame(rows))
    return frames


def clean(df):
    for col in ["title", "company", "location", "description", "job_url", "date_posted", "site"]:
        if col not in df:
            df[col] = ""
    df = df.astype(object).fillna("").astype(str)
    title_ok = df.title.str.contains(STUDENT, case=False, regex=True)
    field_ok = (df.title + " " + df.description).str.contains(ELECTRICAL, case=False, regex=True)
    # without a description, keep any engineering student title and let the person judge
    field_ok |= (df.description == "") & df.title.str.contains("engineer", case=False)
    near = df.location.str.lower().apply(lambda x: any(c in x for c in CITIES))
    df = df[title_ok & field_ok & near].copy()

    def flags(row):
        text = f"{row.title} {row.description}".lower()
        notes = []
        if "2027" in text:
            notes.append("mentions 2027")
        if re.search(r"\b(8|eight)[- ]month", text):
            notes.append("mentions 8 months")
        return ", ".join(notes)

    df["notes"] = [flags(r) for r in df.itertuples()]
    key = df.title.str.lower().str.strip() + "|" + df.company.str.lower().str.strip()
    df = df[~key.duplicated()]
    return df[["title", "company", "location", "date_posted", "site", "notes", "job_url"]]


def write_page(df, new_urls):
    rows = ""
    for r in df.itertuples():
        e = {k: html.escape(str(getattr(r, k))) for k in df.columns}
        tag = "<b>new</b> " if r.job_url in new_urls else ""
        rows += (f"<tr><td><input type=checkbox data-id='{e['job_url']}' aria-label='Applied'></td>"
                 f"<td>{tag}<a href='{e['job_url']}' target=_blank>{e['title']}</a><br>"
                 f"<small>{e['notes']}</small></td><td>{e['company']}</td>"
                 f"<td>{e['location']}</td><td>{e['date_posted']}</td><td>{e['site']}</td></tr>\n")
    PAGE.write_text(f"""<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<title>Co-op openings</title>
<style>
:root {{ color-scheme: light dark }}
body {{ font-family: system-ui, sans-serif; margin: 2rem }}
table {{ border-collapse: collapse; width: 100% }}
td, th {{ text-align: left; padding: .6rem; border-bottom: 1px solid #8885; vertical-align: top }}
tr:has(:checked) {{ opacity: .45 }}
</style>
<h1>{len(df)} co-op openings near Burnaby</h1>
<p>Updated {date.today()}. Tick the box once you've applied.
Also check <a href="https://www.bcit.ca/workplace-education/ejobs/job-seekers/">BCIT eJOBS</a>.</p>
<div style="overflow-x:auto"><table>
<tr><th>Applied<th>Job<th>Company<th>Location<th>Posted<th>Source</tr>
{rows}</table></div>
<script>
for (const box of document.querySelectorAll('input')) {{
  box.checked = localStorage.getItem(box.dataset.id) === '1';
  box.onchange = () => localStorage.setItem(box.dataset.id, box.checked ? '1' : '0');
}}
</script>""", encoding="utf-8")


def main():
    raw = search()
    if raw.empty:
        print("Nothing came back. The sites may be limiting requests; try again later.")
        return
    jobs = clean(raw)
    old = pd.read_csv(CSV).fillna("") if CSV.exists() else pd.DataFrame(columns=jobs.columns)
    new_urls = set(jobs.job_url) - set(old.job_url)
    # keep earlier finds so a posting doesn't vanish between runs
    frames = [f for f in (jobs, old) if not f.empty]
    everything = pd.concat(frames).drop_duplicates("job_url") if frames else jobs
    everything.to_csv(CSV, index=False)
    write_page(everything, new_urls)
    print(f"{len(everything)} jobs saved, {len(new_urls)} new. Open {PAGE.resolve()}")
    webbrowser.open(PAGE.resolve().as_uri())


if __name__ == "__main__":
    main()
