#!/usr/bin/env python3
"""
Job Tracker - Web Frontend (cloud-deployable)

Works in two modes automatically:
  1. Streamlit Community Cloud: reads AWS keys, bucket, and app password
     from st.secrets (set them in the app's Settings -> Secrets).
  2. Local on your Mac: falls back to ~/.jobtrack.json + your local
     'aws configure' credentials. No password needed locally.

Run locally:   streamlit run app.py
"""

import json
import mimetypes
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import boto3
import streamlit as st
from botocore.exceptions import ClientError

CONFIG_PATH = Path.home() / ".jobtrack.json"
INDEX_KEY = "applications/index.json"
PREFIX = "applications/"

# ---------------------------------------------------------------- config

def get_settings():
    """Return (bucket, region, aws_key, aws_secret, password) from
    st.secrets if present, else from local config."""
    try:
        if "S3_BUCKET" in st.secrets:
            return (
                st.secrets["S3_BUCKET"],
                st.secrets.get("AWS_REGION", "us-east-1"),
                st.secrets.get("AWS_ACCESS_KEY_ID"),
                st.secrets.get("AWS_SECRET_ACCESS_KEY"),
                st.secrets.get("APP_PASSWORD"),
            )
    except Exception:
        pass
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
        return cfg["bucket"], cfg["region"], None, None, None
    return None, None, None, None, None


@st.cache_resource
def get_s3(region, key, secret):
    if key and secret:
        return boto3.client("s3", region_name=region,
                            aws_access_key_id=key,
                            aws_secret_access_key=secret)
    return boto3.client("s3", region_name=region)


# ---------------------------------------------------------------- auth

def check_password(expected):
    """Simple password gate. Returns True when unlocked."""
    if not expected:          # no password set (local mode) -> open
        return True
    if st.session_state.get("auth_ok"):
        return True

    st.title("🔒 Job Application Tracker")
    pw = st.text_input("Password", type="password")
    if st.button("Unlock", type="primary"):
        if pw == expected:
            st.session_state["auth_ok"] = True
            st.rerun()
        else:
            st.error("Wrong password.")
    return False


# ---------------------------------------------------------------- s3 helpers

def load_index(s3, bucket):
    try:
        obj = s3.get_object(Bucket=bucket, Key=INDEX_KEY)
        return json.loads(obj["Body"].read())
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return {"applications": []}
        raise


def save_index(s3, bucket, index):
    s3.put_object(Bucket=bucket, Key=INDEX_KEY,
                  Body=json.dumps(index, indent=2).encode("utf-8"),
                  ContentType="application/json")


def slugify(text):
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower())
    return re.sub(r"-+", "-", text).strip("-")


def detect_platform(link):
    link = (link or "").lower()
    for name, marker in [
        ("Workday", "myworkday"), ("Greenhouse", "greenhouse.io"),
        ("Lever", "lever.co"), ("LinkedIn", "linkedin.com"),
        ("Indeed", "indeed.com"), ("iCIMS", "icims.com"),
        ("Ashby", "ashbyhq.com"), ("SmartRecruiters", "smartrecruiters.com"),
        ("Taleo", "taleo.net"),
    ]:
        if marker in link:
            return name
    return ""


def save_application(s3, bucket, company, role, link, notes,
                     jd_file, jd_text, resume_file):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    base_id = f"{today}-{slugify(company)}-{slugify(role)}"
    index = load_index(s3, bucket)
    existing = {a["id"] for a in index["applications"]}
    app_id = base_id if base_id not in existing else f"{base_id}-{uuid.uuid4().hex[:6]}"
    folder = f"{PREFIX}{app_id}/"

    if jd_file is not None:
        suffix = Path(jd_file.name).suffix or ".txt"
        jd_key = folder + "jd" + suffix
        ctype = mimetypes.guess_type(jd_file.name)[0] or "application/octet-stream"
        s3.put_object(Bucket=bucket, Key=jd_key, Body=jd_file.getvalue(),
                      ContentType=ctype)
    else:
        jd_key = folder + "jd.txt"
        s3.put_object(Bucket=bucket, Key=jd_key,
                      Body=jd_text.encode("utf-8"),
                      ContentType="text/plain; charset=utf-8")

    resume_key = folder + resume_file.name
    ctype = mimetypes.guess_type(resume_file.name)[0] or "application/octet-stream"
    s3.put_object(Bucket=bucket, Key=resume_key,
                  Body=resume_file.getvalue(), ContentType=ctype)

    entry = {
        "id": app_id,
        "date": today,
        "added_at": datetime.now(timezone.utc).isoformat(),
        "company": company,
        "role": role,
        "link": link or "",
        "platform": detect_platform(link),
        "status": "applied",
        "notes": notes or "",
        "jd_key": jd_key,
        "resume_key": resume_key,
    }
    s3.put_object(Bucket=bucket, Key=folder + "meta.json",
                  Body=json.dumps(entry, indent=2).encode("utf-8"),
                  ContentType="application/json")
    index["applications"].append(entry)
    save_index(s3, bucket, index)
    return entry, len(index["applications"])


# ---------------------------------------------------------------- UI

st.set_page_config(page_title="Job Tracker", page_icon="📋", layout="centered")

bucket, region, aws_key, aws_secret, password = get_settings()

if bucket is None:
    st.error("Not configured. Locally: run "
             "`python jobtrack.py init --bucket YOUR-BUCKET --region us-east-1`. "
             "On Streamlit Cloud: add S3_BUCKET, AWS_REGION, AWS_ACCESS_KEY_ID, "
             "AWS_SECRET_ACCESS_KEY, APP_PASSWORD in Settings -> Secrets.")
    st.stop()

if not check_password(password):
    st.stop()

st.title("📋 Job Application Tracker")
s3 = get_s3(region, aws_key, aws_secret)

tab_add, tab_view = st.tabs(["➕ New application", "📂 My applications"])

# ---------- ADD TAB ----------
with tab_add:
    company = st.text_input("Company *", placeholder="e.g. Acme Corp")
    role = st.text_input("Role / Job title *", placeholder="e.g. Data Engineer")

    st.markdown("**Job description** — upload a file *or* paste the text")
    jd_file = st.file_uploader("Upload JD file",
                               type=["txt", "pdf", "docx", "md", "html"],
                               key="jd_up")
    jd_text = st.text_area("…or paste JD text here", height=180,
                           placeholder="Paste the full job description…")

    resume_file = st.file_uploader("Resume * (the exact version you used)",
                                   type=["pdf", "docx", "doc", "txt"],
                                   key="resume_up")

    link = st.text_input("Job link (optional)",
                         placeholder="https://company.wd1.myworkdayjobs.com/…")
    notes = st.text_input("Notes (optional)",
                          placeholder="e.g. referred by Sam, salary range…")

    if st.button("💾 Save to S3", type="primary", use_container_width=True):
        if not company.strip() or not role.strip():
            st.error("Company and Role are required.")
        elif resume_file is None:
            st.error("Please upload the resume you used.")
        elif jd_file is None and not jd_text.strip():
            st.error("Provide the JD — upload a file or paste the text.")
        else:
            with st.spinner("Uploading to S3…"):
                try:
                    entry, total = save_application(
                        s3, bucket, company.strip(), role.strip(),
                        link.strip(), notes.strip(), jd_file,
                        jd_text.strip(), resume_file)
                    st.success(f"Saved **{entry['id']}** ✅  "
                               f"(total tracked: {total})")
                    if entry["platform"]:
                        st.caption(f"Platform detected: {entry['platform']}")
                except ClientError as e:
                    st.error(f"AWS error: {e}")

# ---------- VIEW TAB ----------
with tab_view:
    index = load_index(s3, bucket)
    apps = sorted(index["applications"],
                  key=lambda a: a.get("added_at", ""), reverse=True)

    q = st.text_input("🔍 Search", placeholder="company, role, workday, notes…")
    if q:
        ql = q.lower()
        apps = [a for a in apps if ql in json.dumps(a).lower()]

    st.caption(f"{len(apps)} application(s)")

    for a in apps:
        title = f"**{a['company']}** — {a['role']}  ·  {a['date']}"
        if a.get("platform"):
            title += f"  ·  `{a['platform']}`"
        with st.expander(title):
            st.write(f"**Status:** {a.get('status', 'applied')}")
            if a.get("link"):
                st.write(f"**Link:** {a['link']}")
            if a.get("notes"):
                st.write(f"**Notes:** {a['notes']}")

            col1, col2, col3 = st.columns(3)
            with col1:
                try:
                    jd_obj = s3.get_object(Bucket=bucket, Key=a["jd_key"])
                    st.download_button("⬇️ JD", jd_obj["Body"].read(),
                                       file_name=Path(a["jd_key"]).name,
                                       key=f"jd-{a['id']}")
                except ClientError:
                    st.caption("JD missing")
            with col2:
                if a.get("resume_key"):
                    try:
                        r_obj = s3.get_object(Bucket=bucket,
                                              Key=a["resume_key"])
                        st.download_button("⬇️ Resume", r_obj["Body"].read(),
                                           file_name=Path(a["resume_key"]).name,
                                           key=f"r-{a['id']}")
                    except ClientError:
                        st.caption("Resume missing")
            with col3:
                statuses = ["applied", "oa", "interview", "offer", "rejected"]
                cur = a.get("status", "applied")
                new = st.selectbox("Status", statuses,
                                   index=statuses.index(cur) if cur in statuses else 0,
                                   key=f"s-{a['id']}", label_visibility="collapsed")
                if new != cur:
                    a["status"] = new
                    a["status_updated_at"] = datetime.now(timezone.utc).isoformat()
                    s3.put_object(Bucket=bucket,
                                  Key=f"{PREFIX}{a['id']}/meta.json",
                                  Body=json.dumps(a, indent=2).encode("utf-8"),
                                  ContentType="application/json")
                    save_index(s3, bucket, index)
                    st.rerun()
