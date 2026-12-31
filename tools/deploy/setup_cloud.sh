#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# One-time setup of the Google Cloud and GitHub sides of docs/DEPLOYING.md.
#
#   tools/deploy/setup_cloud.sh PROJECT_ID OWNER/REPO [REGION]
#
# Needs gcloud and gh, both signed in, and a project with billing on. Shows what it will
# do and asks first. Safe to run again: what exists is kept, and settings are put back.
# It makes no keys. GitHub signs in with a pass that Google checks and that lasts an hour.
set -euo pipefail

PROJECT=${1:?usage: setup_cloud.sh PROJECT_ID OWNER/REPO [REGION]}
REPO=${2:?usage: setup_cloud.sh PROJECT_ID OWNER/REPO [REGION]}
REGION=${3:-us-central1}
SERVICE=trans
WEB="trans-web@$PROJECT.iam.gserviceaccount.com"
DEPLOYER="trans-deployer@$PROJECT.iam.gserviceaccount.com"
# Google's own sample page: something to be live before the first release.
PLACEHOLDER=us-docker.pkg.dev/cloudrun/container/hello

g() { gcloud "$@" --project="$PROJECT" --quiet; }
have() { g "$@" >/dev/null 2>&1; }
# A new account is not visible everywhere at once, so a grant may need a few tries.
retry() {
  for _ in 1 2 3 4 5 6; do "$@" >/dev/null && return; sleep 10; done
  echo "gave up on: $*" >&2; return 1
}

NUMBER=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
[ "$(gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)')" = True ] || {
  echo "Billing is off for $PROJECT. Turn it on first: docs/DEPLOYING.md, step 1." >&2; exit 1; }
REPO_ID=$(gh api "repos/$REPO" --jq .id)
ME=$(gh api user --jq .id)

cat <<TEXT
Google project $PROJECT, region $REGION:
  - turn on Cloud Run, Artifact Registry and the sign-in services
  - a private image store "trans" that keeps the newest 5 images
  - trans-web, the account the demo runs as, with no permissions at all
  - trans-deployer, which can update this one service and store images
  - sign-in for GitHub, only from $REPO, on main, after approval
  - a public web service "$SERVICE", one instance at most, showing a sample page for now
GitHub $REPO:
  - an environment "production" that only main can use and you approve
  - three variables: the project, the region and the sign-in address. None is secret.
TEXT
read -r -p "Go ahead? [y/N] " answer
[ "$answer" = y ] || { echo "Nothing was changed."; exit 0; }

echo "== services"
g services enable run.googleapis.com artifactregistry.googleapis.com iam.googleapis.com \
  iamcredentials.googleapis.com sts.googleapis.com

echo "== image store"
have artifacts repositories describe trans --location="$REGION" ||
  g artifacts repositories create trans --location="$REGION" --repository-format=docker
policy=$(mktemp)
trap 'rm -f "$policy"' EXIT
cat > "$policy" <<'JSON'
[{"name": "keep-newest", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 5}},
 {"name": "delete-the-rest", "action": {"type": "Delete"}, "condition": {"tagState": "any"}}]
JSON
g artifacts repositories set-cleanup-policies trans --location="$REGION" --policy="$policy" --no-dry-run

echo "== accounts"
have iam service-accounts describe "$WEB" ||
  g iam service-accounts create trans-web --display-name="Runs the Trans demo"
have iam service-accounts describe "$DEPLOYER" ||
  g iam service-accounts create trans-deployer --display-name="Deploys the Trans demo"

echo "== the web service"
have run services describe "$SERVICE" --region="$REGION" ||
  retry g run deploy "$SERVICE" --region="$REGION" --image="$PLACEHOLDER" --service-account="$WEB" \
    --max-instances=1 --min-instances=0 --memory=512Mi --cpu=1
retry g run services add-iam-policy-binding "$SERVICE" --region="$REGION" \
  --member=allUsers --role=roles/run.invoker

echo "== what the deployer may do"
retry g run services add-iam-policy-binding "$SERVICE" --region="$REGION" \
  --member="serviceAccount:$DEPLOYER" --role=roles/run.developer
retry g artifacts repositories add-iam-policy-binding trans --location="$REGION" \
  --member="serviceAccount:$DEPLOYER" --role=roles/artifactregistry.writer
retry g iam service-accounts add-iam-policy-binding "$WEB" \
  --member="serviceAccount:$DEPLOYER" --role=roles/iam.serviceAccountUser

echo "== sign-in from GitHub"
have iam workload-identity-pools describe github --location=global ||
  g iam workload-identity-pools create github --location=global --display-name="GitHub Actions"
# The number, not the name: a name can be given up and taken by somebody else.
rule="assertion.repository_id == '$REPO_ID' && assertion.ref == 'refs/heads/main' && assertion.environment == 'production'"
verb=create-oidc
have iam workload-identity-pools providers describe trans --location=global \
  --workload-identity-pool=github && verb=update-oidc
g iam workload-identity-pools providers "$verb" trans --location=global --workload-identity-pool=github \
  --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository_id=assertion.repository_id" \
  --attribute-condition="$rule"
POOL="projects/$NUMBER/locations/global/workloadIdentityPools/github"
retry g iam service-accounts add-iam-policy-binding "$DEPLOYER" --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/$POOL/attribute.repository_id/$REPO_ID"

echo "== GitHub"
gh api -X PUT "repos/$REPO/environments/production" --input - >/dev/null <<JSON
{"reviewers": [{"type": "User", "id": $ME}],
 "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
branches=$(gh api "repos/$REPO/environments/production/deployment-branch-policies" --jq '.branch_policies[].name')
case "$branches" in
  main) ;;
  "") gh api -X POST "repos/$REPO/environments/production/deployment-branch-policies" -f name=main >/dev/null ;;
  *) echo "The production environment allows other branches too: $branches. Remove them on GitHub." >&2; exit 1 ;;
esac
gh variable set GCP_REGION -R "$REPO" --body "$REGION"
gh variable set GCP_WIF_PROVIDER -R "$REPO" --body "$POOL/providers/trans"
# Last, because this one switches the deploy job on.
gh variable set GCP_PROJECT -R "$REPO" --body "$PROJECT"

echo
echo "Done. Address: $(g run services describe "$SERVICE" --region="$REGION" --format='value(status.url)')"
echo "Still to do by hand: the spend cap. docs/DEPLOYING.md, step 3."
