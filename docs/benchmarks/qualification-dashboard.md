# Model qualification GitHub Pages dashboard

The [qualification matrix](https://kieransimkin.github.io/potbot/) is generated
from the validated offline catalogue on the current main commit. The site
lists all existing model roles and all identified audit-only specialities,
with easy, medium and difficult fixed-horizon gates. Each cell includes every
passing model/configuration, raw count, 95% Wilson lower confidence bound,
exact scoped evidence, and explicit gaps. Model installation, deployment
availability and live admission are separate.

The generator uses the same validated catalogue and coverage function as
Potbot's offline qualification CLI. It produces static HTML, local CSS/JS and
a public-safe JSON projection, never raw model outputs, prompt history,
private source records, host paths, credentials or full runtime descriptors.
Search, difficulty and coverage filters work without external services.

After merging the workflow, configure the repository's **Settings → Pages →
Build and deployment → Source → GitHub Actions** once. If Pages is not yet
enabled, the deployment will remain blocked by that setting, rather than
silently changing repository visibility. Protect the github-pages environment
so only main can deploy. The build runs on pull requests (preview artifact
only) and every push to main; the deployment job has Pages write and OIDC
permissions only on main. The page displays the exact source commit and
catalogue SHA-256. CI does not run models, download weights or grant live routing.

Local preview (from the repository root, with the package installed using
the existing development environment):

    uv run --locked python scripts/generate_qualification_pages.py --output _site --revision <full-commit-sha>
    uv run --locked python -m http.server 8000 --directory _site

The generated site folder contains only index.html, dashboard.css, dashboard.js
and qualification-matrix.json. The expected site URL becomes live only after
GitHub Pages configuration and a successful workflow deployment.
