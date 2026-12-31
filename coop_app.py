"""Co-op tracker window. Keep in the same folder as coop_finder.py.  Run: python coop_app.py"""
import email
import email.utils
import html
import imaplib
import json
import re
import threading
import tkinter as tk
import webbrowser
from datetime import date
from email.header import decode_header, make_header
from pathlib import Path
from urllib.parse import quote_plus
from tkinter import messagebox, simpledialog, ttk

import pandas as pd

import coop_finder

HERE = Path(__file__).parent
coop_finder.CSV = HERE / "jobs.csv"
DATA = HERE / "tracker.json"
TABS = ["To apply", "Applied", "Next steps", "Accepted", "Rejected", "Unfit schedule", "Wrong field", "Closed for now", "Hidden", "Deleted"]

# Checked in this order: rejection emails often also say "thank you for applying"
RULES = [
    ("Rejected", r"unfortunately|not (to )?(be )?(mov|proceed|advanc|progress|continu)\w*|(pursu|proceed|mov)\w* (forward )?with (other|another)|unable to (offer|move)|not (be )?successful|no longer (being )?consider|not (been )?selected|other candidates|position has been filled|regret to inform"),
    ("Accepted", r"pleased to offer|offer of employment|offer letter|we.d like to offer you"),
    ("Next steps", r"invit\w+ (you )?(to|for) (an? )?\w* ?interview|schedule (an?|your) (interview|call|phone)|online assessment|coding challenge|your availability"),
    ("Applied", r"thank(s| you) for (applying|your application|your interest)|application (has been |was )?(received|submitted|sent)"),
]


def load():
    jobs = json.loads(DATA.read_text(encoding="utf-8")) if DATA.exists() else {}
    if coop_finder.CSV.exists():
        for r in pd.read_csv(coop_finder.CSV).fillna("").to_dict("records"):
            if any(words(j["title"]) == words(r["title"]) and short_name(j["company"]) == short_name(r["company"])
                   for j in jobs.values() if j["status"] not in ("Deleted", "Closed for now")):
                continue  # same posting under another link
            jobs.setdefault(r["job_url"], {
                "title": r["title"], "company": r["company"], "location": r["location"],
                "url": r["job_url"], "status": "To apply", "updated": "", "email": ""})
    for job in jobs.values():  # tidy entries saved by earlier versions
        job["title"] = clean_title(job["title"])
    return jobs


def save():
    DATA.write_text(json.dumps(jobs, indent=1), encoding="utf-8")


def set_status(job, status, subject=""):
    job.update(status=status, updated=str(date.today()))
    if subject:
        job["email"] = subject


def body_text(msg):
    parts = {}
    for part in msg.walk():
        if part.get_content_type() in ("text/plain", "text/html"):
            raw = part.get_payload(decode=True) or b""
            parts.setdefault(part.get_content_type(), raw.decode("utf-8", "replace"))
    page = re.sub(r"(?is)<(style|script).*?</\1>|<[^>]+>", " ", parts.get("text/html", ""))
    text = html.unescape(parts.get("text/plain", "") + "\n" + page)
    return re.sub(r"[ \t\xa0]+", " ", text)


ATS = r"linkedin|indeed|workday|greenhouse|lever\.co|ashby|icims|smartrecruiters|successfactors|taleo|jobvite|workable|bamboohr|rippling|dayforce|oraclecloud|avature|eightfold|phenom"


def clean_title(title):
    title = " ".join(html.unescape(title).split())
    return re.sub(r" (position|role)$", "", title, flags=re.I)


def employer(sender, subject, body):
    """The company that is hiring, not the platform that sent the email."""
    text = f"{subject}\n{body[:3000]}"
    owned = re.search(r"(?:\bat|\bwith|\bto|\bjoining) ([A-Z][\w&\-]*(?: [A-Z][\w&\-]*){0,3}), an? [\w ]{0,20}?(?:company|business)\b", text)
    if owned:
        return owned.group(1)
    for pattern in (r"(?i:application (?:to|for) .{3,90}? at) ([A-Z][^.!,|\n]{1,50})",
                    r"(?i:applying (?:to|at|with)|application (?:to|at|with)|sent to|interest in (?:joining|working (?:at|for|with)|a career (?:at|with)|careers (?:at|with))) ([A-Z][^.!,|:\n]{1,50})"):
        for found in re.findall(pattern, text):
            found = re.split(r" (?i:for|has|team|we|position)\b", found)[0].strip(" -")
            if len(found) > 1 and not re.search(r"(?i)\b(the|our|this|a|an|position|role|intern|internship|co-?op|student|engineer)\b", found):
                return found
    name, address = email.utils.parseaddr(sender)
    name = re.sub(r"(?i)\b(careers?|recruiting|recruitment|talent( acquisition)?|hiring|team|hr|workday|via .*)\b|@.*", "", name).strip(" .-|")
    if len(name) > 2 and not re.search(GENERIC + "|" + ATS, name, re.I):
        return name
    local, _, domain = address.partition("@")
    if re.search(ATS, domain, re.I) and len(local) > 2 and not re.search(r"(?i)reply|notif|career|job|mail|talent|recruit|info|system", local):
        return local.title()
    return ""


def words(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def short_name(company):
    """'PCL Construction', 'PCL Constructors Inc.' and 'PCL' all become 'pcl'."""
    drop = r"\b(inc|ltd|limited|llc|corp|corporation|co|company|group|canada|technologies|technology|solutions|construction|constructors|international|systems|engineering|industries|and)\b"
    return " ".join(re.sub(drop, " ", words(company)).split()) or words(company)


def same_company(job_company, text):
    name = short_name(job_company)
    return len(name) > 2 and re.search(rf"\b{re.escape(name)}\b", short_name(text)) is not None


def title_words(title):
    filler = {"co", "op", "coop", "intern", "internship", "student", "summer", "winter", "fall", "spring",
              "term", "month", "months", "the", "of", "a", "position", "role", "engineering", "engineer"}
    return {w for w in words(title).split() if w not in filler and not w.isdigit()}


def similar(a, b):
    x, y = title_words(a), title_words(b)
    if not x or not y:
        return words(a) == words(b)
    return len(x & y) / len(x | y) >= 0.6


def email_title(subject, body):
    """The job title an email names, or an empty string."""
    for text in (subject, body[:3000]):
        for pattern in (r"(?:application (?:to|for)|applying (?:to|for)|applied (?:to|for)|interest in)(?: the| our)? (.{4,90}?)(?: position| role| opening| opportunity| at | with |[.!\n]|$)",
                        r"position of (.{4,90}?)(?: at |[.!,\n]|$)"):
            for found in re.findall(pattern, text, re.I):
                if re.search(coop_finder.STUDENT + "|engineer|technician", found, re.I):
                    return found.strip(" -:")
    return ""


def merge_duplicates():
    """Remove unnamed email entries that repeat a position already in the list."""
    for key, mail in list(jobs.items()):
        if not key.startswith("mail:") or key not in jobs:
            continue
        if mail["title"] != "Position from email":  # a named entry that repeats a listed position
            twin = next((j for k, j in jobs.items() if k != key and same_company(j["company"], mail["company"])
                         and similar(j["title"], mail["title"])), None)
            if twin:
                if twin["status"] == "To apply":
                    set_status(twin, mail["status"], mail["email"])
                del jobs[key]
            continue
        others = [j for k, j in jobs.items() if k != key and same_company(j["company"], mail["company"])]
        if any(j["status"] == mail["status"] for j in others):
            del jobs[key]
        elif len(others) == 1:
            set_status(others[0], mail["status"], mail["email"])
            del jobs[key]


GENERIC = r"linkedin|indeed|workday|greenhouse|lever|icims|smartrecruiters|successfactors|no.?reply|notification|google"


def add_job_record(key, title, company, location, status, subject=""):
    jobs[key] = {"company": company, "title": title, "location": location, "url": key,
                 "status": status, "updated": str(date.today()), "email": subject}


def alert_jobs(body):
    """Student postings listed in a LinkedIn job alert: title, company, location, then the link."""
    added, block = 0, []
    for line in (x.strip() for x in body.splitlines()):
        link = re.search(r"https://\S*linkedin\.com/\S*jobs/view/(\d+)", line)
        if link:
            # drop badges such as "2 school alumni" or "Actively recruiting"
            text = [x for x in block if not re.search(r"alum|connection|recruiting|easily|be an early|apply with", x, re.I)]
            block = []
            if len(text) < 3:
                continue
            title, company, location = text[-3:]
            url = f"https://www.linkedin.com/jobs/view/{link.group(1)}"
            local = any(c in location.lower() for c in coop_finder.CITIES + ["remote"])
            known = any(j["url"] == url or (similar(j["title"], title) and same_company(j["company"], company)
                                                and j["status"] not in ("Deleted", "Closed for now"))
                        for j in jobs.values())
            if local and not known and re.search(coop_finder.STUDENT, title, re.I) \
                    and re.search(coop_finder.ELECTRICAL + "|engineer", title, re.I):
                add_job_record(url, title, company, location, "To apply")
                added += 1
        elif not line or set(line) <= {"-"}:
            continue
        else:
            block.append(line)
    return added


def handle_email(sender, subject, body):
    """Return (updated, added, company that needs a manual check)."""
    text = f"{subject} {body}".lower().replace("\u2019", "'")
    status = next((s for s, rule in RULES if re.search(rule, text)), None)
    if not status:
        return 0, 0, ""
    head = f"{sender} {subject}"
    same = [j for j in jobs.values() if same_company(j["company"], head)]
    title = clean_title(email_title(subject, body))
    company = employer(sender, subject, body)
    if not same and company:
        same = [j for j in jobs.values() if same_company(j["company"], company) or same_company(company, j["company"])]
    if not same:  # company named only in the body of the message
        found = [j for j in jobs.values() if j["status"] in ("Applied", "Next steps") and same_company(j["company"], body)]
        if len({short_name(j["company"]) for j in found}) == 1:
            same = found
    if not same:
        return 0, new_from_email(company, subject, text, status, title), ""
    blank = [j for j in same if j["title"] == "Position from email" and j["email"] == subject]
    if title and blank:  # fill in an entry that was added without a job title
        blank[0]["title"] = title
        return 1, 0, ""
    if any(j.get("ignored") == subject or (j["email"] == subject and j["status"] == status) for j in same):
        return 0, 0, ""  # already dealt with this email
    if title:
        hits = [j for j in same if similar(title, j["title"])]
        if not hits:
            blank = [j for j in same if j["title"] == "Position from email"]
            if blank:
                blank[0]["title"] = title
                hits = blank[:1]
            else:  # a second position at the same company
                name = same[0]["company"]
                add_job_record(f"mail:{name}:{title}", title, name, "", status, subject)
                return 0, 1, ""
    else:
        active = [j for j in same if j["status"] in ("Applied", "Next steps")]
        hits = active if len(active) == 1 else same if len(same) == 1 else []
        if not hits:
            return 0, 0, "" if status == "Applied" else same[0]["company"]
    job = hits[0]
    if job["status"] in (status, "Deleted") or (status == "Applied" and job["status"] != "To apply"):
        return 0, 0, ""
    set_status(job, status, subject)
    return 1, 0, ""


def new_from_email(company, subject, text, status, title):
    """Add an application at a company the list doesn't have yet."""
    if len(company) < 2 or not re.search(r"appli|interview|candida", text):
        return 0
    title = title or "Position from email"
    add_job_record(f"mail:{company}:{title}", title, company, "", status, subject)
    return 1


def process_mails(mails):
    updated = added = 0
    unclear = set()
    for sender, subject, body in mails:
        if "jobalerts" in sender.lower() or "jobs-listings" in sender.lower():
            added += alert_jobs(body)
            continue
        u, a, check = handle_email(sender, subject, body)
        updated, added = updated + u, added + a
        if check:
            unclear.add(check)
    merge_duplicates()
    return updated, added, sorted(unclear)


def read_gmail(address, password):
    box = imaplib.IMAP4_SSL("imap.gmail.com")
    box.login("".join(address.split()), "".join(password.split()))
    box.select("INBOX", readonly=True)  # cannot delete or change mail
    query = '"newer_than:120d (application OR applying OR interview OR assessment OR offer OR candidacy OR candidate OR candidates OR unfortunately OR from:jobalerts-noreply@linkedin.com OR from:jobs-listings@linkedin.com OR from:jobs-noreply@linkedin.com)"'
    ids = box.search(None, "X-GM-RAW", query)[1][0].split()
    mails = []
    for i in ids[-500:]:  # oldest first, so the newest email wins
        msg = email.message_from_bytes(box.fetch(i, "(BODY.PEEK[])")[1][0][1])
        head = lambda k: str(make_header(decode_header(msg.get(k, ""))))
        mails.append((head("From"), head("Subject"), body_text(msg)))
    box.logout()
    return mails


# name|area|careers page (blank = opens a web search for their careers page)
COMPANIES = """
BC Hydro|Burnaby/Vancouver|https://www.bchydro.com/work-with-us/Careers/apprenticeships-training-coops/coop-educational-program.html
Powertech Labs|Surrey|https://powertechlabs.com/about-us/careers/
FortisBC|Surrey|https://careers.fortisbc.com
Delta-Q Technologies|Burnaby/Vancouver|https://apply.workable.com/delta-q/
Zaber Technologies|Vancouver|https://www.zaber.com/careers
Norsat|Richmond|https://www.norsat.com/pages/careers
MDA Space|Richmond|https://mda.space/careers
Semtech|Richmond|https://www.semtech.com/careers
D-Wave|Burnaby|https://www.dwavequantum.com/company/careers/
Kardium|Burnaby|
Ballard|Burnaby|
EnerSys|Burnaby|
Microchip|Burnaby|
General Fusion|Richmond|
Corvus Energy|Richmond|
Wexxar BEL|Richmond|
Food Process Solutions|Richmond|
Saltworks Technologies|Richmond|
Arrow Speed Controls|Richmond|
ANDRITZ Automation|Richmond|
Cogent Industrial Technologies|Richmond|
Crawford Packaging|Richmond|
Arlo|Richmond|
Envo Drive Systems|Burnaby|
Red Rabbit Robotics|Burnaby|
Cellula Robotics|Burnaby|
Vitacore Industries|Burnaby|
Phasor Engineering|Burnaby|
EMS-Tech|Burnaby|
Primary Engineering and Construction|Burnaby|
MistyWest|Vancouver|
Hitachi Rail|Metro Vancouver|
Hatch|Vancouver|
BBA|Vancouver|
Stantec|Metro Vancouver|
WSP|Metro Vancouver|
AES Engineering|Metro Vancouver|
Makers|Vancouver|
AtkinsRéalis|Metro Vancouver|https://careers.atkinsrealis.com/interns-co-ops-canada
Introba|Metro Vancouver|
Vancouver Airport Authority|Richmond|
Samsara|Remote possible (check)|
Brown and Caldwell|Metro Vancouver|
Schneider Electric|Metro Vancouver|
Siemens|Metro Vancouver|
TransLink|Metro Vancouver|
"""
HIDDEN = HERE / "hidden_companies.json"


def all_companies():
    found = {}
    for line in COMPANIES.strip().splitlines():
        name, area, url = line.split("|")
        found[name] = (area, url)
    extra = HERE / "companies.txt"
    if extra.exists():
        for line in extra.read_text(encoding="utf-8-sig").splitlines():
            if "|" in line and not line.startswith("#"):
                name, url = [x.strip() for x in line.split("|", 1)]
                found[name] = (found.get(name, ("", ""))[0], url)
    for j in jobs.values():  # employers that turned up in a job search
        name = short_name(j["company"])
        if name and not any(name in short_name(k) or short_name(k) in name for k in found):
            found[j["company"]] = (j["location"], "")
    return found


def refresh_companies():
    companies.delete(*companies.get_children())
    rows = []
    for name, (area, url) in all_companies().items():
        if (name in hidden) != show_hidden.get():
            continue
        key = short_name(name)
        count = sum(j["status"] not in ("Hidden", "Deleted") and (key in short_name(j["company"])) for j in jobs.values())
        rows.append((-count, name.lower(), name, area, count or ""))
    for _, _, name, area, count in sorted(rows):
        companies.insert("", "end", iid=name, values=(name, area, count))
    book.tab(companies.master, text=f"Companies ({len(rows)})")
    decorate()


# Company websites, used to find the careers page for entries without a direct link
DOMAINS = dict(line.split("|") for line in """
Kardium|kardium.com
Ballard|ballard.com
EnerSys|enersys.com
Microchip|microchip.com
General Fusion|generalfusion.com
Corvus Energy|corvusenergy.com
Wexxar BEL|wexxar.com
Food Process Solutions|foodprocesssolutions.com
Saltworks Technologies|saltworkstech.com
Arrow Speed Controls|arrowspeed.com
ANDRITZ Automation|andritz.com
Cogent Industrial Technologies|cogentind.com
Crawford Packaging|crawfordpackaging.com
Arlo|arlo.com
Envo Drive Systems|envodrive.com
Cellula Robotics|cellula.com
Vitacore Industries|vitacore.ca
MistyWest|mistywest.com
Hitachi Rail|hitachirail.com
Hatch|hatch.com
BBA|bba.ca
Stantec|stantec.com
WSP|wsp.com
AES Engineering|aesengr.com
Brown and Caldwell|brownandcaldwell.com
Schneider Electric|se.com
Siemens|siemens.com
TransLink|translink.ca
Samsara|samsara.com
Introba|introba.com
Vancouver Airport Authority|yvr.ca
""".strip().splitlines())


def find_careers(domain):
    """Follow the careers link on the company's own home page, else open the home page."""
    home = f"https://www.{domain}"
    try:
        page = coop_finder.requests.get(home, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        links = coop_finder.BeautifulSoup(page.text, "html.parser").find_all("a", href=True)
        for word in ("career", "job", "join us", "join our"):
            for a in links:
                if word in f"{a.get_text(' ')} {a['href']}".lower() and a["href"].startswith(("http", "/")):
                    return coop_finder.urljoin(page.url, a["href"])
        return page.url
    except coop_finder.requests.RequestException:
        return home


def open_careers(name):
    url = all_companies()[name][1]
    if url:
        webbrowser.open(url)
    elif name in DOMAINS:
        background("Finding the careers page…", lambda: find_careers(DOMAINS[name]), webbrowser.open)
    else:
        webbrowser.open(f"https://www.google.com/search?q={quote_plus(name + ' careers British Columbia')}")


def positions(name):
    key = short_name(name)
    return {url: j for url, j in jobs.items() if key in short_name(j["company"])}


ABOUT = dict(line.split("|") for line in """
BC Hydro|BC's public electric utility: dams, transmission and distribution.
Powertech Labs|BC Hydro subsidiary known for high-voltage and equipment testing.
FortisBC|Gas and electricity utility.
Delta-Q Technologies|Battery chargers for electric vehicles and equipment.
Zaber Technologies|Precision motorized positioning stages used in labs and industry.
Norsat|Satellite and RF communication equipment.
MDA Space|Space robotics (Canadarm) and satellite systems.
Semtech|Analog chips, LoRa wireless and IoT products.
D-Wave|Quantum computers.
Kardium|Medical device maker working on atrial fibrillation treatment.
Ballard|Hydrogen fuel cells for buses, trucks, rail and marine.
EnerSys|Batteries, chargers and power systems.
Microchip|Microcontrollers and other semiconductors.
General Fusion|Developing fusion energy technology.
Corvus Energy|Battery energy storage for ships.
Wexxar BEL|Case erecting and sealing machines for packaging lines.
Food Process Solutions|Industrial food freezing and cooling equipment.
Saltworks Technologies|Industrial water and wastewater treatment systems.
Arrow Speed Controls|Motor control centres, control panels and automation.
ANDRITZ Automation|Industrial automation engineering for process plants.
Cogent Industrial Technologies|Control system integration.
Crawford Packaging|Packaging supplies and automation equipment.
Arlo|Wireless home security cameras.
Envo Drive Systems|E-bikes and light electric vehicle technology.
Red Rabbit Robotics|Robotics startup.
Cellula Robotics|Underwater robots and subsea systems.
Vitacore Industries|Protective masks and materials manufacturing.
Phasor Engineering|Engineering firm; check their site for current focus.
EMS-Tech|Conveyor and ship unloading systems for bulk materials.
Primary Engineering and Construction|Engineering and construction firm.
MistyWest|Hardware and embedded product design consultancy.
Hitachi Rail|Railway signalling and train control.
Hatch|Engineering consultancy for mining, metals, energy and infrastructure.
BBA|Consultancy strong in power, mining and industrial engineering.
Stantec|Large design consultancy: buildings, water, energy.
WSP|Large engineering consultancy: buildings, transport, power.
AES Engineering|Electrical consulting for building design.
Brown and Caldwell|Water and environmental engineering consultancy.
Schneider Electric|Electrical distribution and automation equipment.
Siemens|Industrial automation, grid and infrastructure technology.
TransLink|Runs Metro Vancouver transit, including SkyTrain.
Makers|Vancouver company that posted a Summer 2027 electrical intern role.
AtkinsRéalis|Large engineering firm (formerly SNC-Lavalin): power, nuclear, transit.
Introba|Building engineering consultancy.
Vancouver Airport Authority|Runs YVR; has hired engineering co-ops.
Samsara|IoT sensors and software for vehicle fleets and operations.
""".strip().splitlines())


def positions(name):
    key = short_name(name)
    return {u: j for u, j in jobs.items() if key in short_name(j["company"]) and j["status"] != "Deleted"}


def edit(urls):
    """Correct the company or job title by hand."""
    for url in urls[:1]:
        for field, label in (("company", "Company"), ("title", "Job title")):
            value = simpledialog.askstring("Edit", label + ":", initialvalue=jobs[url][field])
            if value:
                jobs[url][field] = value.strip()
        refresh()


def undelete(urls):
    """Put deleted positions back where they were."""
    urls = [u for u in urls if jobs[u]["status"] == "Deleted"]
    if not urls:
        messagebox.showinfo("Undelete", "Click Show deleted, select a job, then click Undelete.")
        return
    for url in urls:
        set_status(jobs[url], jobs[url].get("before", "To apply"))
    refresh()


QUICK_NOTES = ["No cover letter", "Sent cover letter", "Follow up", "Has referral", "Interview prep", "Check the term"]


def edit_note(urls):
    """Write a note on the selected position(s)."""
    if not urls:
        messagebox.showinfo("Note", "Select a job first.")
        return
    win = tk.Toplevel(root, bg=BG, padx=px(16), pady=px(14))
    win.title("Note")
    win.transient(root)
    job = jobs[urls[0]]
    tk.Label(win, text=f"{job['company']}: {job['title']}", bg=BG, fg=TEXT, font=("Segoe UI Semibold", 12),
             wraplength=px(460), justify="left").pack(anchor="w")
    chips = tk.Frame(win, bg=BG)
    chips.pack(anchor="w", pady=px(10))
    box = tk.Text(win, width=52, height=4, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat",
                  padx=px(10), pady=px(8), wrap="word", font=("Segoe UI", 11))

    def add(text):
        current = box.get("1.0", "end").strip()
        box.delete("1.0", "end")
        box.insert("1.0", f"{current}; {text}" if current else text)

    for i, text in enumerate(QUICK_NOTES):
        ttk.Button(chips, text=text, command=lambda t=text: add(t)).grid(row=i // 3, column=i % 3, padx=2, pady=2, sticky="ew")
    box.pack(fill="x")
    box.insert("1.0", job.get("note", ""))

    def keep():
        for url in urls:
            jobs[url]["note"] = " ".join(box.get("1.0", "end").split())
        win.destroy()
        refresh()

    ttk.Button(win, text="Save note", style="Accent.TButton", command=keep).pack(anchor="e", pady=(px(10), 0))
    win.wait_visibility()
    win.grab_set()
    box.focus_set()


def reset(urls):
    """Undo a wrong tick, and stop the same email from moving it again."""
    for url in urls:
        jobs[url]["ignored"] = jobs[url]["email"]
        set_status(jobs[url], "To apply")
        jobs[url]["email"] = ""
    refresh()


def delete(urls):
    if urls and messagebox.askyesno("Delete", f"Delete {len(urls)} position(s)?"):
        for url in urls:
            if jobs[url]["status"] != "Deleted":
                jobs[url]["before"] = jobs[url]["status"]
            set_status(jobs[url], "Deleted")  # kept on file so a new search can't bring it back
        refresh()


pages = {}  # company name -> function that redraws its open page
page = None


def open_company(event=None):
    for name in companies.selection()[:1]:
        company_page(name)


def close_page():
    global page
    if page:
        page.destroy()
        page = None
        pages.clear()
        bar.pack(fill="x")
        bar2.pack(fill="x")
        detail.pack(side="bottom", fill="x")
        finder.pack(fill="x")
        book.pack(fill="both", expand=True, padx=px(16), pady=(0, px(16)))


def company_page(name):
    global page
    close_page()
    for widget in (bar, bar2, finder, detail, book):
        widget.pack_forget()
    page = tk.Frame(root, bg=BG)
    page.pack(fill="both", expand=True, padx=px(16), pady=(0, px(16)))
    top = tk.Frame(page, bg=BG)
    top.pack(fill="x")
    ttk.Button(top, text="← Back", command=close_page).pack(side="left")
    tk.Label(top, text=name, bg=BG, fg=TEXT, font=("Segoe UI Semibold", 18)).pack(side="left", padx=px(14))
    tk.Label(page, text=ABOUT.get(name, "No summary yet. Check the careers page."), bg=PANEL, fg=TEXT,
             anchor="w", justify="left", padx=px(14), pady=px(12), font=("Segoe UI", 11)).pack(fill="x", pady=px(10))
    tools = ttk.Frame(page)
    tools.pack(fill="x")
    table = ttk.Treeview(page, columns=("t", "s", "l", "u", "n"), show="headings")
    for col, label, width in [("t", "Position", 340), ("s", "Status", 120), ("l", "Location", 180), ("u", "Updated", 90), ("n", "Notes", 250)]:
        table.heading(col, text=label)
        table.column(col, width=px(width))
    table.pack(fill="both", expand=True, pady=(px(10), 0))
    for status, colour in COLOURS.items():
        table.tag_configure(status, foreground=colour)

    def draw():
        keep = table.selection()
        table.delete(*table.get_children())
        for url, j in positions(name).items():
            table.insert("", "end", iid=url, tags=(j["status"],),
                         values=(j["title"], j["status"], j["location"], j["updated"], j.get("note", "")))
        table.selection_set([u for u in keep if table.exists(u)])

    def set_picked(status):
        for url in table.selection():
            set_status(jobs[url], status)
        refresh()

    def open_picked(event=None):
        for url in table.selection():
            if url.startswith("http"):
                webbrowser.open(url)

    def add_position():
        title = simpledialog.askstring("Add position", "Job title:")
        if title:
            key = f"manual:{name}:{title}"
            jobs[key] = {"company": name, "title": title, "location": "", "url": key,
                         "status": "To apply", "updated": "", "email": ""}
            refresh()

    for text, command in [("Open posting", open_picked), ("✓ I applied", lambda: set_picked("Applied")),
                          ("Undo applied", lambda: reset(table.selection())),
                          ("Unfit schedule", lambda: set_picked("Unfit schedule")),
                          ("Wrong field", lambda: set_picked("Wrong field")),
                          ("Closed for now", lambda: set_picked("Closed for now")),
                          ("Delete", lambda: delete(table.selection())), ("Add position", add_position),
                          ("✎ Note", lambda: edit_note(table.selection())),
                          ("Careers page", lambda: open_careers(name))]:
        ttk.Button(tools, text=text, command=command).pack(side="left", padx=(0, px(4)))
    flow(tools)
    table.bind("<Double-1>", open_picked)
    fit_columns(table, [32, 12, 18, 10, 28])
    pages[name] = draw
    draw()


def toggle_hide():
    for name in companies.selection():
        hidden.symmetric_difference_update({name})
    HIDDEN.write_text(json.dumps(sorted(hidden)), encoding="utf-8")
    refresh_companies()


def refresh():
    for name, tree in trees.items():
        tree.delete(*tree.get_children())
        for url, j in jobs.items():
            if j["status"] == name:
                tree.insert("", "end", iid=url, values=(j["company"], j["title"], j["location"], j["updated"], j.get("note", ""), j["email"]))
        book.tab(tree.master, text=f"{name} ({len(tree.get_children())})")
    save()
    refresh_companies()


def selected():
    i = book.index("current")  # tab 0 is Companies
    return trees[TABS[i - 1]].selection() if i else ()


def move(status):
    for url in selected():
        set_status(jobs[url], status)
    refresh()


def open_job(event=None):
    if not book.index("current"):
        return open_company()
    for url in selected():
        if url.startswith("http"):
            webbrowser.open(url)


def add_job():
    company = simpledialog.askstring("Add job", "Company name:")
    title = company and simpledialog.askstring("Add job", "Job title:")
    if title:
        key = f"manual:{company}:{title}"
        jobs[key] = {"company": company, "title": title, "location": "", "url": key,
                     "status": "To apply", "updated": "", "email": ""}
        refresh()


def background(label, work, done):
    """Run slow work off the main thread so the window stays responsive."""
    result = {}

    def run():
        try:
            result["value"] = work()
        except Exception as error:
            result["error"] = error

    thread = threading.Thread(target=run, daemon=True)

    def poll():
        if thread.is_alive():
            root.after(300, poll)
            return
        for b in slow_buttons:
            b.config(state="normal")
        note.set("")
        if "error" in result:
            messagebox.showerror("That didn't work", str(result["error"]))
        else:
            done(result["value"])

    for b in slow_buttons:
        b.config(state="disabled")
    note.set(label)
    thread.start()
    poll()


def find_jobs():
    def work():
        raw = coop_finder.search()
        if raw.empty:
            raise RuntimeError("No results. The job sites may be limiting requests.")
        found = coop_finder.clean(raw)
        found.to_csv(coop_finder.CSV, index=False)

    def done(_):
        for url, job in load().items():
            jobs.setdefault(url, job)
        refresh()

    background("Searching, this takes a few minutes…", work, done)


def check_gmail():
    global login
    if not login:
        address = simpledialog.askstring("Gmail", "Gmail address:")
        password = address and simpledialog.askstring("Gmail", "16-letter app password:", show="*")
        if not password:
            return
        login = (address, password)

    def done(mails):
        changed, added, unclear = process_mails(mails)
        refresh()
        messagebox.showinfo("Gmail checked", f"{changed} update(s) and {added} new position(s) from {len(mails)} emails."
                            + ("\nCould not tell which position, check: " + ", ".join(unclear) if unclear else ""))

    def work():
        global login
        try:
            return read_gmail(*login)
        except imaplib.IMAP4.error as error:
            login = None  # ask again next time
            raise RuntimeError(f"Gmail refused the sign-in or search: {error}")

    background("Reading Gmail…", work, done)


jobs, login = load(), None
try:  # sharper text on Windows
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except (ImportError, AttributeError, OSError):
    pass
root = tk.Tk()
root.title("Co-op tracker")
root.geometry("1200x650")
bar = ttk.Frame(root, padding=8)
bar.pack(fill="x")
slow_buttons = [ttk.Button(bar, text="Find jobs", command=find_jobs),
                ttk.Button(bar, text="Check Gmail", command=check_gmail)]
for b in slow_buttons:
    b.pack(side="left", padx=2)
for text, command in [("✓ I applied", lambda: move("Applied")), ("Open", open_job), ("Hide / unhide company", toggle_hide), ("Add job", add_job)]:
    ttk.Button(bar, text=text, command=command).pack(side="left", padx=2)
choice = ttk.Combobox(bar, values=TABS, state="readonly", width=12)
choice.set("Move to…")
choice.bind("<<ComboboxSelected>>", lambda e: (move(choice.get()), choice.set("Move to…")))
choice.pack(side="left", padx=8)
note = tk.StringVar()
ttk.Label(bar, textvariable=note).pack(side="left")

book = ttk.Notebook(root)
book.pack(fill="both", expand=True)
hidden = set(json.loads(HIDDEN.read_text(encoding="utf-8"))) if HIDDEN.exists() else set()
show_hidden = tk.BooleanVar(value=False)
ttk.Checkbutton(bar, text="Show hidden", variable=show_hidden,
                command=lambda: refresh_companies()).pack(side="left", padx=4)
home = ttk.Frame(book)
book.add(home, text="Companies")
companies = ttk.Treeview(home, columns=("c", "a", "n"), show="headings")
for col, label, width in [("c", "Company", 320), ("a", "Area", 220), ("n", "Positions", 130)]:
    companies.heading(col, text=label)
    companies.column(col, width=width)
side = ttk.Scrollbar(home, command=companies.yview)
companies.configure(yscrollcommand=side.set)
side.pack(side="right", fill="y")
companies.pack(fill="both", expand=True)
companies.bind("<Double-1>", open_company)

trees = {}
for name in TABS:
    frame = ttk.Frame(book)
    book.add(frame, text=name)
    tree = ttk.Treeview(frame, columns=("c", "t", "l", "u", "n", "e"), show="headings")
    for col, label, width in [("c", "Company", 180), ("t", "Job", 340), ("l", "Location", 160),
                              ("u", "Updated", 90), ("n", "Notes", 220), ("e", "Latest email", 220)]:
        tree.heading(col, text=label)
        tree.column(col, width=width)
    scroll = ttk.Scrollbar(frame, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    tree.bind("<Double-1>", open_job)
    trees[name] = tree
# ---- appearance ----
BG, PANEL, ROW, TEXT, MUTED, ACCENT = "#0c0f1d", "#161a2f", "#1f2440", "#f1f2ff", "#9aa0c3", "#7c5cff"
COLOURS = {"To apply": "#5ac8fa", "Applied": "#b794ff", "Next steps": "#ffcc4d",
           "Accepted": "#4ade80", "Rejected": "#ff6b81", "Unfit schedule": "#ff9f5a",
           "Wrong field": "#94a3b8",
           "Closed for now": "#2dd4bf"}
scale = root.winfo_fpixels("1i") / 96
px = lambda n: int(n * scale)
root.geometry(f"{min(px(1200), root.winfo_screenwidth() - 40)}x{min(px(750), root.winfo_screenheight() - 80)}")
root.configure(bg=BG)
style = ttk.Style()
style.theme_use("clam")
style.configure(".", background=BG, foreground=TEXT, fieldbackground=PANEL, bordercolor=PANEL,
                lightcolor=PANEL, darkcolor=PANEL, troughcolor=BG, font=("Segoe UI", 10))
style.configure("TButton", background=ROW, padding=(px(14), px(7)), borderwidth=0)
style.map("TButton", background=[("active", ACCENT), ("disabled", PANEL)], foreground=[("disabled", MUTED)])
style.configure("TCheckbutton", indicatorbackground=PANEL, indicatorforeground=TEXT)
style.map("TCheckbutton", background=[("active", BG)])
style.configure("TCombobox", arrowcolor=TEXT, padding=px(5))
style.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", TEXT)])
style.configure("TScrollbar", background=ROW, arrowcolor=TEXT)
style.configure("TNotebook", borderwidth=0)
style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(px(5), px(8)), font=("Segoe UI", 9))
style.map("TNotebook.Tab", background=[("selected", ACCENT)], foreground=[("selected", "white")])
style.configure("Treeview", background=PANEL, fieldbackground=PANEL, rowheight=px(32), borderwidth=0)
style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "white")])
style.configure("Treeview.Heading", background=BG, foreground=MUTED, padding=px(8), font=("Segoe UI Semibold", 10))
style.map("Treeview.Heading", background=[("active", ROW)])

header = tk.Frame(root, bg=BG)
header.pack(fill="x", before=bar, padx=px(16), pady=(px(14), 0))
stripe = tk.Frame(root, bg=BG, height=px(4))
stripe.pack(fill="x", before=header)
for colour in ["#7c5cff", "#5ac8fa", "#4ade80"]:
    tk.Frame(stripe, bg=colour, height=px(4)).pack(side="left", fill="x", expand=True)
tk.Label(header, text="Co-op tracker", bg=BG, fg=TEXT, font=("Segoe UI Semibold", 22)).pack(side="left")
query = tk.StringVar()
ttk.Entry(header, textvariable=query, width=30).pack(side="right", ipady=px(4))
tk.Label(header, text="Search", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="right", padx=px(8))

# ---- rounded shapes ----
def mix(a, b, t):
    """Blend two colours, used to smooth the curved edges."""
    return "#" + "".join(f"{round(int(a[i:i+2], 16) * t + int(b[i:i+2], 16) * (1 - t)):02x}" for i in (1, 3, 5))


pictures = []


def pill(colour, behind, radius):
    size = radius * 2 + 4
    picture = tk.PhotoImage(width=size, height=size)
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            dx = max(radius - x - 0.5, x + 0.5 - (size - radius), 0)
            dy = max(radius - y - 0.5, y + 0.5 - (size - radius), 0)
            row.append(mix(colour, behind, min(max(radius + 0.5 - (dx * dx + dy * dy) ** 0.5, 0), 1)))
        rows.append("{" + " ".join(row) + "}")
    picture.put(" ".join(rows))
    pictures.append(picture)  # tkinter drops images that nothing refers to
    return picture


R = px(10)
for prefix, normal, hover in [("", ROW, ACCENT), ("Accent.", ACCENT, "#9a80ff")]:
    element = f"{prefix or 'Plain.'}round"
    style.element_create(element, "image", pill(normal, BG, R), ("disabled", pill(PANEL, BG, R)),
                         ("active", pill(hover, BG, R)), border=R, sticky="nsew")
    style.layout(prefix + "TButton", [(element, {"sticky": "nsew", "children": [
        ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})])
style.configure("TButton", padding=(px(6), px(2)), anchor="center", width=0)
style.element_create("Round.field", "image", pill(PANEL, BG, R), border=R, sticky="nsew")
style.layout("TEntry", [("Round.field", {"sticky": "nsew", "children": [
    ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})])
style.configure("TEntry", padding=(px(8), px(2)), insertcolor=TEXT)
for way, side, sticky in [("Vertical", "Vertical", "ns"), ("Horizontal", "Horizontal", "ew")]:
    style.element_create(f"{way}.Round.thumb", "image", pill("#3a4170", BG, px(5)), border=px(5), sticky="nsew")
    style.layout(f"{way}.TScrollbar", [(f"{side}.Scrollbar.trough", {"sticky": sticky, "children": [
        (f"{way}.Round.thumb", {"expand": "1", "sticky": "nsew"})]})])
    style.configure(f"{way}.TScrollbar", troughcolor=BG, borderwidth=0)

# ---- the sections, as one scrolling row of cards ----
style.layout("Flat.TNotebook.Tab", [])
style.configure("Flat.TNotebook", background=BG, borderwidth=0)
book.configure(style="Flat.TNotebook")
SECTIONS = ["Companies", *TABS]
W, H, GAP = px(185), px(84), px(12)
cards = tk.Frame(root, bg=BG)
cards.pack(fill="x", before=bar, padx=px(16), pady=px(10))
strip = tk.Canvas(cards, bg=BG, height=H, highlightthickness=0, cursor="hand2",
                  scrollregion=(0, 0, len(SECTIONS) * (W + GAP) - GAP, H))
strip.pack(fill="x")
slide = ttk.Scrollbar(cards, orient="horizontal", command=strip.xview)
slide.pack(fill="x", pady=(px(6), 0))
strip.configure(xscrollcommand=slide.set)
card_art = {on: pill(colour, BG, px(16)) for on, colour in [(False, PANEL), (True, "#2b2f57")]}


def rounded_box(canvas, x, y, width, height, radius, colour):
    for cx, cy in [(x, y), (x + width - 2 * radius, y), (x, y + height - 2 * radius),
                   (x + width - 2 * radius, y + height - 2 * radius)]:
        canvas.create_oval(cx, cy, cx + 2 * radius, cy + 2 * radius, fill=colour, outline=colour)
    canvas.create_rectangle(x + radius, y, x + width - radius, y + height, fill=colour, outline=colour)
    canvas.create_rectangle(x, y + radius, x + width, y + height - radius, fill=colour, outline=colour)


def draw_sections():
    strip.delete("all")
    current = book.index("current")
    for i, name in enumerate(SECTIONS):
        x, colour = i * (W + GAP), COLOURS.get(name, ACCENT)
        fill = "#2b2f57" if i == current else PANEL
        rounded_box(strip, x, 0, W, H, px(18), fill)
        rounded_box(strip, x + px(14), px(18), px(6), H - px(36), px(3), colour)
        total = sum(n not in hidden for n in all_companies()) if i == 0 else sum(j["status"] == name for j in jobs.values())
        strip.create_text(x + px(32), px(30), text=total, anchor="w", fill=TEXT, font=("Segoe UI Semibold", 20))
        strip.create_text(x + px(32), px(62), text=name, anchor="w", fill=TEXT if i == current else MUTED,
                          font=("Segoe UI", 10))


def pick_section(event):
    i = int(strip.canvasx(event.x) // (W + GAP))
    if 0 <= i < len(SECTIONS):
        close_page()
        book.select(i)
        draw_sections()


def wheel(event):
    strip.xview_scroll(-1 if event.delta > 0 or event.num == 4 else 1, "units")


strip.configure(xscrollincrement=px(60))
strip.bind("<Button-1>", pick_section)
for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
    strip.bind(sequence, wheel)
def section_changed(event=None):
    """Redraw, and slide the row so the chosen card is on screen."""
    i, total = book.index("current"), len(SECTIONS) * (W + GAP)
    left, right = strip.xview()
    if i * (W + GAP) < left * total or (i * (W + GAP) + W) > right * total:
        strip.xview_moveto(i * (W + GAP) / total)
    draw_sections()


book.bind("<<NotebookTabChanged>>", section_changed)

for tree in [companies, *trees.values()]:
    tree.tag_configure("odd", background=ROW)
    for col in tree["columns"]:
        tree.column(col, width=px(tree.column(col, "width")))


def decorate():
    """Apply the search box, row stripes and card totals after a redraw."""
    for draw in list(pages.values()):
        draw()
    wanted = query.get().lower()
    for tree in [companies, *trees.values()]:
        for item in tree.get_children():
            if wanted not in " ".join(map(str, tree.item(item, "values"))).lower():
                tree.delete(item)
        for i, item in enumerate(tree.get_children()):
            tree.item(item, tags=("odd",) if i % 2 else ())
    draw_sections()


bar.configure(padding=(px(16), px(4), px(16), px(6)))
bar2 = ttk.Frame(root, padding=(px(16), 0, px(16), px(10)))
bar2.pack(fill="x", before=book)
for text, command in [("Undo applied", lambda: reset(selected())), ("Unfit schedule", lambda: move("Unfit schedule")),
                      ("Wrong field", lambda: move("Wrong field")),
                      ("Closed for now", lambda: move("Closed for now")),
                      ("Delete position", lambda: delete(selected())), ("Edit name", lambda: edit(selected())),
                      ("Show deleted", lambda: book.select(TABS.index("Deleted") + 1)),
                      ("Undelete", lambda: undelete(selected()))]:
    ttk.Button(bar2, text=text, command=command).pack(side="left", padx=2)
for text, url in [("Runway ↗", "https://app.joinrunway.io/"),
                  ("BCIT eJOBS ↗", "https://www.bcit.ca/workplace-education/ejobs/job-seekers/")]:
    ttk.Button(header, text=text, style="Accent.TButton",
               command=lambda u=url: webbrowser.open(u)).pack(side="right", padx=2)
style.configure("Accent.TButton", background=ACCENT, foreground="white")
style.map("Accent.TButton", background=[("active", "#9a80ff")])
for button in slow_buttons:
    button.configure(style="Accent.TButton")
style.configure("Accent.TButton", padding=(px(6), px(2)), anchor="center", width=0)
book.pack_configure(padx=px(16), pady=(0, px(16)))
detail = ttk.Frame(root, padding=(px(16), 0, px(16), px(12)))
detail.pack(side="bottom", fill="x", before=book)
about = tk.StringVar(value="Select a job to see its details. Right-click for more options.")
ttk.Button(detail, text="✎ Note", style="Accent.TButton", command=lambda: edit_note(selected())).pack(side="right")
tk.Label(detail, textvariable=about, bg=PANEL, fg=TEXT, anchor="w", justify="left", padx=px(12), pady=px(8),
         font=("Segoe UI", 10)).pack(side="left", fill="x", expand=True, padx=(0, px(8)))


def show_detail(event=None):
    picked = [u for u in selected() if u in jobs]
    if picked:
        j = jobs[picked[0]]
        about.set(f"{j['company']}  •  {j['title'][:70]}\nNote: {j.get('note') or 'none yet'}")
    else:
        about.set("Select a job to see its details. Right-click for more options.")


def right_click(event):
    tree = event.widget
    row = tree.identify_row(event.y)
    if not row:
        return
    if row not in tree.selection():
        tree.selection_set(row)
    menu = tk.Menu(root, tearoff=0, bg=PANEL, fg=TEXT, activebackground=ACCENT)
    menu.add_command(label="Open posting", command=open_job)
    menu.add_command(label="Add or edit note", command=lambda: edit_note(selected()))
    move_menu = tk.Menu(menu, tearoff=0, bg=PANEL, fg=TEXT, activebackground=ACCENT)
    for status in TABS[:-1]:
        move_menu.add_command(label=status, command=lambda s=status: move(s))
    menu.add_cascade(label="Move to", menu=move_menu)
    menu.add_command(label="Delete", command=lambda: delete(selected()))
    menu.tk_popup(event.x_root, event.y_root)


for tree in trees.values():
    tree.bind("<<TreeviewSelect>>", show_detail)
    tree.bind("<Button-3>", right_click)
book.bind("<<NotebookTabChanged>>", show_detail, add="+")


# ---- fit everything to the window ----
def flow(frame):
    """Lay buttons out left to right, wrapping to a new line when the window is narrow."""
    items = frame.winfo_children()
    for item in items:
        item.pack_forget()
    frame.configure(padding=0)

    def arrange(event=None):
        width, pad, gap = frame.winfo_width(), px(16), px(8)
        tall = max(item.winfo_reqheight() for item in items)
        x, y = pad, 0
        for item in items:
            wide = item.winfo_reqwidth()
            if x > pad and x + wide > width - pad:
                x, y = pad, y + tall + gap
            item.place(x=x, y=y, width=wide, height=tall)
            x += wide + gap
        frame.configure(height=y + tall + gap)

    frame.bind("<Configure>", arrange)


def fit_columns(table, weights):
    """Share the table's width between its columns so none get cut off."""
    def arrange(event):
        for col, weight in zip(table["columns"], weights):
            table.column(col, width=int((event.width - 4) * weight / sum(weights)), minwidth=40)

    table.bind("<Configure>", arrange)


flow(bar)
flow(bar2)
fit_columns(companies, [5, 3, 2])
for tree in trees.values():
    fit_columns(tree, [15, 27, 14, 10, 17, 17])
try:
    root.state("zoomed")  # open full screen on Windows
except tk.TclError:
    pass
root.minsize(px(800), px(560))


# search bar directly above the list (replaces the small one in the header)
for widget in header.winfo_children():
    if widget.winfo_class() == "TEntry" or (widget.winfo_class() == "Label" and widget.cget("text") == "Search"):
        widget.destroy()
finder = ttk.Frame(root, padding=(px(16), 0, px(16), px(8)))
finder.pack(fill="x", before=book)
tk.Label(finder, text="🔍 Search this list", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left", padx=(0, px(8)))
ttk.Button(finder, text="Clear", command=lambda: query.set("")).pack(side="right", padx=(px(8), 0))
search_box = ttk.Entry(finder, textvariable=query, font=("Segoe UI", 11))
search_box.pack(side="left", fill="x", expand=True, ipady=px(4))
search_box.bind("<Escape>", lambda e: query.set(""))
root.bind("<Control-f>", lambda e: search_box.focus_set())


merge_duplicates()
query.trace_add("write", lambda *args: refresh())
refresh()
root.mainloop()
