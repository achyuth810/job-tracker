# Job Application Tracker (S3)

Saves every job application (JD + resume + job link) to your AWS S3 bucket.

## Folder structure

```
job-tracker/
├── jobtrack.py        <- THE CODE (main tool, don't edit)
├── requirements.txt   <- python packages needed
├── jd.txt             <- scratch file: paste the current JD here
├── resumes/           <- keep your resume PDF versions here
└── README.md          <- this file
```

## One-time setup (do once)

Open this folder in VS Code, open terminal (Ctrl+`), then:

```
pip install -r requirements.txt
pip install awscli
aws configure
python jobtrack.py init --bucket YOUR-UNIQUE-BUCKET-NAME --region us-east-1
```

(`aws configure` asks for your AWS Access Key ID and Secret Key —
get them from AWS Console -> IAM -> Users -> Security credentials.)

## Every time you apply (daily use)

1. Paste the JD into `jd.txt` and save it
2. Run:

```
python jobtrack.py add --company "Acme" --role "Data Engineer" --link "https://acme.wd1.myworkdayjobs.com/..." --jd jd.txt --resume resumes/resume_acme.pdf
```

## Retrieve later

```
python jobtrack.py list                    # show all applications
python jobtrack.py search workday          # search anything
python jobtrack.py get <ID>                # download JD + resume back
python jobtrack.py open <ID>               # open the job link
python jobtrack.py status <ID> interview   # update status
```
