#!/usr/bin/env python3
"""
jobtrack - Job Application Tracker backed by AWS S3

Saves each job application (JD + resume + link + notes) to S3 in an
organized structure, maintains a searchable index, and lets you
retrieve everything later.

S3 layout:
  s3://<bucket>/applications/index.json
  s3://<bucket>/applications/<app_id>/jd.txt          (or original JD file)
  s3://<bucket>/applications/<app_id>/<resume file>
  s3://<bucket>/applications/<app_id>/meta.json

Usage examples:
  jobtrack add --company "Acme Corp" --role "Data Engineer" \
               --link "https://acme.wd1.myworkdayjobs.com/..." \
               --jd jd.txt --resume ~/resumes/resume_acme.pdf \
               --notes "Referred by Sam"

  jobtrack add --company "Acme" --role "DE" --link "..." --jd-text "paste JD here" --resume r.pdf

  jobtrack list
  jobtrack list --company acme
  jobtrack search workday          # searches company, role, link, notes
  jobtrack get 2026-06-12-acme-corp-data-engineer        # downloads files
  jobtrack open 2026-06-12-acme-corp-data-engineer       # prints the job link

First-time setup:
  pip install boto3
  aws configure                    # or set AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY
  jobtrack init --bucket my-job-apps-bucket --region us-east-1
"""

import argparse
import json
import mimetypes
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import boto3
    from botocore.exceptions import ClientError, NoCredentialsError
except ImportError:
    print("boto3 is not installed. Run:  pip install boto3")
    sys.exit(1)

CONFIG_PATH = Path.home() / ".jobtrack.json"
INDEX_KEY = "applications/index.json"
PREFIX = "applications/"


# ---------------------------------------------------------------- config

def load_config():
    if not CONFIG_PATH.exists():
        print("Not configured yet. Run:")
        print("  jobtrack init --bucket <your-bucket-name> --region <region>")
        sys.exit(1)
    with open(CONFIG_PATH) as f:
        return json.load(f)


def cmd_init(args):
    cfg = {"bucket": args.bucket, "region": args.region}
    s3 = boto3.client("s3", region_name=args.region)

    # Create bucket if it doesn't exist
    try:
        s3.head_bucket(Bucket=args.bucket)
        print(f"Bucket '{args.bucket}' found.")
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code in ("404", "NoSuchBucket"):
            print(f"Bucket '{args.bucket}' not found. Creating it...")
            params = {"Bucket": args.bucket}
            if args.region != "us-east-1":
                params["CreateBucketConfiguration"] = {
                    "LocationConstraint": args.region
                }
            s3.create_bucket(**params)
            # Block all public access — this is your personal data
            s3.put_public_access_block(
                Bucket=args.bucket,
                PublicAccessBlockConfiguration={
                    "BlockPublicAcls": True,
                    "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True,
                    "RestrictPublicBuckets": True,
                },
            )
            print("Bucket created with public access blocked.")
        elif code in ("403",):
            print("Bucket exists but you don't have access to it. "
                  "Pick a different (globally unique) bucket name.")
            sys.exit(1)
        else:
            raise

    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"Config saved to {CONFIG_PATH}")


def s3_client(cfg):
    return boto3.client("s3", region_name=cfg["region"])


# ---------------------------------------------------------------- index

def load_index(s3, bucket):
    try:
        obj = s3.get_object(Bucket=bucket, Key=INDEX_KEY)
        return json.loads(obj["Body"].read())
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return {"applications": []}
        raise


def save_index(s3, bucket, index):
    s3.put_object(
        Bucket=bucket,
        Key=INDEX_KEY,
        Body=json.dumps(index, indent=2).encode("utf-8"),
        ContentType="application/json",
    )


def slugify(text):
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower())
    return re.sub(r"-+", "-", text).strip("-")


# ---------------------------------------------------------------- add

def cmd_add(args):
    cfg = load_config()
    s3 = s3_client(cfg)
    bucket = cfg["bucket"]

    # --- gather JD content
    jd_key_name = None
    jd_body = None
    jd_source_path = None
    if args.jd:
        jd_source_path = Path(args.jd).expanduser()
        if not jd_source_path.exists():
            print(f"JD file not found: {jd_source_path}")
            sys.exit(1)
        jd_key_name = "jd" + (jd_source_path.suffix or ".txt")
    elif args.jd_text:
        jd_body = args.jd_text.encode("utf-8")
        jd_key_name = "jd.txt"
    else:
        # interactive paste
        print("Paste the JD text below. Finish with an empty line + Ctrl-D "
              "(Ctrl-Z then Enter on Windows):")
        jd_body = sys.stdin.read().encode("utf-8")
        if not jd_body.strip():
            print("No JD provided. Aborting.")
            sys.exit(1)
        jd_key_name = "jd.txt"

    # --- resume
    resume_path = None
    if args.resume:
        resume_path = Path(args.resume).expanduser()
        if not resume_path.exists():
            print(f"Resume file not found: {resume_path}")
            sys.exit(1)

    # --- build app id
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    base_id = f"{today}-{slugify(args.company)}-{slugify(args.role)}"
    app_id = base_id

    index = load_index(s3, bucket)
    existing_ids = {a["id"] for a in index["applications"]}
    if app_id in existing_ids:
        app_id = f"{base_id}-{uuid.uuid4().hex[:6]}"

    folder = f"{PREFIX}{app_id}/"

    # --- upload JD
    jd_key = folder + jd_key_name
    if jd_source_path:
        ctype = mimetypes.guess_type(str(jd_source_path))[0] or "application/octet-stream"
        s3.upload_file(str(jd_source_path), bucket, jd_key,
                       ExtraArgs={"ContentType": ctype})
    else:
        s3.put_object(Bucket=bucket, Key=jd_key, Body=jd_body,
                      ContentType="text/plain; charset=utf-8")

    # --- upload resume
    resume_key = None
    if resume_path:
        resume_key = folder + resume_path.name
        ctype = mimetypes.guess_type(str(resume_path))[0] or "application/octet-stream"
        s3.upload_file(str(resume_path), bucket, resume_key,
                       ExtraArgs={"ContentType": ctype})

    # --- meta + index entry
    entry = {
        "id": app_id,
        "date": today,
        "added_at": datetime.now(timezone.utc).isoformat(),
        "company": args.company,
        "role": args.role,
        "link": args.link or "",
        "platform": detect_platform(args.link or ""),
        "status": args.status,
        "notes": args.notes or "",
        "jd_key": jd_key,
        "resume_key": resume_key,
    }
    s3.put_object(Bucket=bucket, Key=folder + "meta.json",
                  Body=json.dumps(entry, indent=2).encode("utf-8"),
                  ContentType="application/json")

    index["applications"].append(entry)
    save_index(s3, bucket, index)

    print(f"Saved application: {app_id}")
    print(f"  JD     -> s3://{bucket}/{jd_key}")
    if resume_key:
        print(f"  Resume -> s3://{bucket}/{resume_key}")
    if entry["link"]:
        print(f"  Link   -> {entry['link']}")
    print(f"Total applications tracked: {len(index['applications'])}")


def detect_platform(link):
    link = link.lower()
    for name, marker in [
        ("Workday", "myworkday"),
        ("Greenhouse", "greenhouse.io"),
        ("Lever", "lever.co"),
        ("LinkedIn", "linkedin.com"),
        ("Indeed", "indeed.com"),
        ("iCIMS", "icims.com"),
        ("Ashby", "ashbyhq.com"),
        ("SmartRecruiters", "smartrecruiters.com"),
        ("Taleo", "taleo.net"),
    ]:
        if marker in link:
            return name
    return ""


# ---------------------------------------------------------------- list / search

def print_table(apps):
    if not apps:
        print("No applications found.")
        return
    print(f"{'ID':<48} {'COMPANY':<20} {'ROLE':<28} {'STATUS':<10} PLATFORM")
    print("-" * 118)
    for a in apps:
        print(f"{a['id']:<48} {a['company'][:19]:<20} "
              f"{a['role'][:27]:<28} {a.get('status','applied')[:9]:<10} "
              f"{a.get('platform','')}")
    print(f"\n{len(apps)} application(s). Use 'jobtrack get <ID>' to download, "
          f"'jobtrack open <ID>' for the link.")


def cmd_list(args):
    cfg = load_config()
    s3 = s3_client(cfg)
    apps = load_index(s3, cfg["bucket"])["applications"]
    if args.company:
        apps = [a for a in apps if args.company.lower() in a["company"].lower()]
    if args.status:
        apps = [a for a in apps if a.get("status", "").lower() == args.status.lower()]
    apps.sort(key=lambda a: a.get("added_at", ""), reverse=True)
    print_table(apps)


def cmd_search(args):
    cfg = load_config()
    s3 = s3_client(cfg)
    apps = load_index(s3, cfg["bucket"])["applications"]
    q = args.query.lower()
    hits = [a for a in apps if q in json.dumps(a).lower()]
    hits.sort(key=lambda a: a.get("added_at", ""), reverse=True)
    print_table(hits)


# ---------------------------------------------------------------- get / open / status

def find_app(index, app_id):
    for a in index["applications"]:
        if a["id"] == app_id:
            return a
    # allow prefix match if unique
    matches = [a for a in index["applications"] if a["id"].startswith(app_id)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        print("Ambiguous ID. Matches:")
        for m in matches:
            print(f"  {m['id']}")
        sys.exit(1)
    print(f"No application found with id '{app_id}'. Run 'jobtrack list'.")
    sys.exit(1)


def cmd_get(args):
    cfg = load_config()
    s3 = s3_client(cfg)
    bucket = cfg["bucket"]
    app = find_app(load_index(s3, bucket), args.id)

    out_dir = Path(args.out or app["id"])
    out_dir.mkdir(parents=True, exist_ok=True)

    keys = [k for k in (app.get("jd_key"), app.get("resume_key")) if k]
    keys.append(f"{PREFIX}{app['id']}/meta.json")
    for key in keys:
        dest = out_dir / Path(key).name
        s3.download_file(bucket, key, str(dest))
        print(f"Downloaded {dest}")
    if app.get("link"):
        print(f"Job link: {app['link']}")


def cmd_open(args):
    cfg = load_config()
    s3 = s3_client(cfg)
    app = find_app(load_index(s3, cfg["bucket"]), args.id)
    if not app.get("link"):
        print("No link saved for this application.")
        return
    print(app["link"])
    try:
        import webbrowser
        webbrowser.open(app["link"])
    except Exception:
        pass


def cmd_status(args):
    cfg = load_config()
    s3 = s3_client(cfg)
    bucket = cfg["bucket"]
    index = load_index(s3, bucket)
    app = find_app(index, args.id)
    app["status"] = args.new_status
    app["status_updated_at"] = datetime.now(timezone.utc).isoformat()
    # also refresh meta.json
    s3.put_object(Bucket=bucket, Key=f"{PREFIX}{app['id']}/meta.json",
                  Body=json.dumps(app, indent=2).encode("utf-8"),
                  ContentType="application/json")
    save_index(s3, bucket, index)
    print(f"{app['id']} -> status: {args.new_status}")


# ---------------------------------------------------------------- main

def main():
    p = argparse.ArgumentParser(prog="jobtrack",
                                description="Track job applications in S3")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="Configure bucket and region")
    sp.add_argument("--bucket", required=True)
    sp.add_argument("--region", default="us-east-1")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("add", help="Save a new application")
    sp.add_argument("--company", required=True)
    sp.add_argument("--role", required=True)
    sp.add_argument("--link", help="Job posting URL (Workday etc.)")
    sp.add_argument("--jd", help="Path to JD file (txt/pdf/docx)")
    sp.add_argument("--jd-text", help="JD pasted as text")
    sp.add_argument("--resume", help="Path to the resume you used")
    sp.add_argument("--notes", help="Any notes")
    sp.add_argument("--status", default="applied")
    sp.set_defaults(func=cmd_add)

    sp = sub.add_parser("list", help="List applications")
    sp.add_argument("--company")
    sp.add_argument("--status")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("search", help="Search company/role/link/notes")
    sp.add_argument("query")
    sp.set_defaults(func=cmd_search)

    sp = sub.add_parser("get", help="Download JD + resume for an application")
    sp.add_argument("id")
    sp.add_argument("--out", help="Output folder (default: app id)")
    sp.set_defaults(func=cmd_get)

    sp = sub.add_parser("open", help="Print/open the saved job link")
    sp.add_argument("id")
    sp.set_defaults(func=cmd_open)

    sp = sub.add_parser("status", help="Update application status")
    sp.add_argument("id")
    sp.add_argument("new_status",
                    help="e.g. applied, oa, interview, offer, rejected")
    sp.set_defaults(func=cmd_status)

    args = p.parse_args()
    try:
        args.func(args)
    except NoCredentialsError:
        print("AWS credentials not found. Run 'aws configure' or set "
              "AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY.")
        sys.exit(1)


if __name__ == "__main__":
    main()