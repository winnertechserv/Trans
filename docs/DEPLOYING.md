# Deploying the public demo

This puts the **invented** portfolio on the internet, on Google Cloud Run. Your own data has
no part in it: the container holds only the files named in `.dockerignore`, and the app
refuses to start in public mode beside a real database. To use Trans yourself, run it on your
own computer.

## What happens to a change

1. **Pull request.** The container is built, started and tested in a browser, and scanned
   for known holes, next to the usual tests and scans.
2. **Merge.** The same is done on `main`. The deploy then waits for you to approve it.
3. **Approve.** If every check on that commit passed, the image that was tested is started
   beside the live one, with no visitors, and tested there.
4. **Switch.** All visitors move to it, and the tests run again on the real address.
5. **If those fail**, visitors go back to the version before, and the run is marked failed.

A failure in step 3 changes nothing for visitors. Between 4 and 5 they can meet a bad
version for as long as the tests take.

## Setting it up, once

**1. A Google Cloud project with billing.** Make one at
[console.cloud.google.com](https://console.cloud.google.com/projectcreate), only for this, and
link a billing account. Google asks for a card even if nothing is ever charged.

**2. Run the setup script**, with [gcloud](https://cloud.google.com/sdk/docs/install) and
[gh](https://cli.github.com) installed and signed in. It lists what it will make and asks
before it starts.

```bash
tools/deploy/setup_cloud.sh YOUR_PROJECT_ID OWNER/REPO
```

It creates no password or key. Google lets in only this repository, only from `main`, and
only in a job you approved.

**3. A spend cap.** In the console, open Billing, then Budgets & alerts, then Create budget.
Choose **Spend cap enforcement** (an alerts-only budget does not stop anything, and cannot be
changed into a cap later), this project, the Cloud Run service, monthly, and a small amount
such as $5. At the cap Google pauses the demo until the next month.

**4. The first release.** Merge something, or re-run the latest Deploy run on `main`, and
approve it. Until then the address shows Google's sample page.

**5. Make the check required.** Add `Container` to the required checks on `main`.

## What it costs

A quiet demo is expected to fit in Cloud Run's free monthly allowance: it stops when nobody is
visiting and never runs more than one instance. That is an expectation, not a promise. Someone
who keeps it busy all month would go past the allowance, which is what the cap is for.

The cap covers Cloud Run only. Stored images are billed separately; the newest five are kept
and the rest deleted, to stay near the free allowance. Look at the billing page after the
first week.

## Going back a version by hand

```bash
gcloud run revisions list --service trans --region us-central1
```

```bash
gcloud run services update-traffic trans --region us-central1 --to-revisions REVISION=100
```

The next approved deploy moves visitors forward again.

## Taking it down

```bash
gcloud run services delete trans --region us-central1
```

Then delete the `GCP_PROJECT` variable on GitHub, which switches the deploy job off. Deleting
the Google project removes everything at once.
