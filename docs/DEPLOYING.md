# Deploying the public demo

This puts the **invented** portfolio on the internet as plain files, on Firebase Hosting. No
part of Trans runs there, and your own data has no part in it: the files are made from a clean
copy holding only the code and the sample. To use Trans yourself, run it on your own computer.
A clone or fork needs none of this, and its deploy job is skipped.

## What happens to a change

1. **Pull request.** The demo is saved as files (`tools/site/build.py`) and those files are
   tested in a browser, next to the usual tests and scans.
2. **Merge.** The same is done on `main`. The deploy then waits for you to approve it.
3. **Approve.** If every other check on that commit passed, the tested files go to a temporary
   address and are tested there. It is public but hard to guess, and is deleted afterwards.
4. **Go live.** The same uploaded version becomes the live site, and the tests run again on
   the real address.
5. **If those fail**, or the job is stopped part way, the version before comes back and the run
   is marked failed. If there was none before, the site is switched off.

A failure in step 3 changes nothing for visitors. Between 4 and 5 they can meet a bad version
for as long as the tests take.

`tools/deploy/release.py` does steps 3 to 5. It is standard-library Python and talks to
Firebase directly.

## What has to be set up, once

| Where | What |
|---|---|
| Firebase | a project used only for this, on the free Spark plan, with Hosting turned on |
| Google Cloud, same project | an account `trans-deployer` that may change Hosting and nothing else |
| Google Cloud, same project | sign-in from GitHub for that account: only this repository, only `main`, only the `production` environment |
| GitHub | an environment `production`, limited to `main`, with you as its required reviewer |
| GitHub | three repository variables: `FIREBASE_PROJECT`, `GCP_WIF_PROVIDER` and `FIREBASE_SITE` |

None of the variables is secret, and no password or key is stored. Set `FIREBASE_SITE` last:
it is what switches the deploy job on.

After the first merge, add `Saved demo` to the required checks on `main`.

## What it costs

Nothing, and no card is needed on the Spark plan. It has limits instead of bills: 10 GB of
files, and visitor traffic that Google's pages give as 360 MB a day in one place and 10 GB a
month in another. Past the traffic limit the site is switched off until the next month. The
demo is about 1.4 MB before compression, and opening every main tab in one market sends about
0.13 MB.

## Refreshing the figures

They stay as they were on the day the files were made, and the page says which day that was.
Any approved deploy refreshes them. To do it without a change, open the latest Deploy run on
`main`, choose **Re-run all jobs**, and approve it.

## Going back a version by hand

In the [Firebase console](https://console.firebase.google.com), open Hosting, find the release
you want in the release history, and choose **Roll back**. The next approved deploy moves the
site forward again.

## Taking it down

Delete the `FIREBASE_SITE` variable on GitHub, which switches the deploy job off. Then delete
the Firebase project, which removes the site and everything else in it.
