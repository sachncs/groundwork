# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The starter groundwork.yaml that a new project begins from.

write() puts a commented configuration in place. Every key is one
word, every block is shown with its defaults, and config.load()
accepts the file as written, so a project starts valid and is edited
from there.

Typical use:

    >>> import pathlib, tempfile
    >>> from groundwork.settings import config
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     path = pathlib.Path(folder) / "groundwork.yaml"
    ...     write(path)
    ...     config.load(path).access.mode
    'user'
"""

import os
import pathlib

from groundwork.core import errors

TEMPLATE = """\
# groundwork.yaml: every key is one word; nesting carries context.
# Durations are a count and a unit: s, m, h, d or w. No secrets here.
version: "0.5"

bundle:
  path: ./bundle               # the OKF folder, kept in Git
  producer: groundwork

models:
  builder: {provider: gemini, model: gemini-x}
  agent: {provider: gemini, model: gemini-x}    # evaluation only
  # Agent roles write words; code checks every reply, none gates.
  # paraphraser: {provider: gemini, model: gemini-x}  # rewords questions
  # synthesizer: {provider: gemini, model: gemini-x}  # drafts dual ones
  # solvers:                   # two different models write the SQL
  #   - {provider: gemini, model: gemini-x}
  #   - {provider: claude, model: claude-x}
  # triage: {provider: gemini, model: gemini-x}   # explains for evolve
  temperature: 0
  egress: deny                 # deny: Vertex, or ollama on this machine

sources:
  - name: warehouse
    kind: bigquery
    projects: [example]
    datasets: [sales]
    history: {enabled: false, days: 90}   # opt in to query history
    samples: true                # false keeps data values out of the bundle
  # - {name: requests, kind: logs, project: example, logs: [requests]}
  # - {name: files, kind: storage, bucket: example, prefixes: [raw/]}
  # - {name: filings, kind: xbrl, entities: ["0000320193"],
  #    elements: {pat: "us-gaap:ProfitLoss"}, agent: GROUNDWORK_AGENT}
  # - {name: shop, kind: sqlite, path: ./shop/shop.sqlite,
  #    discover: [dictionary]}  # history too, with history.path

packs: []                      # domain packs, such as [finance]

documents: {}                  # e.g. statements: {bucket: gs://x/,
                               #   extractor: documentai, processor: ...,
                               #   currency: INR, xbrl: filings,
                               #   readers: {auditors: ["group:a@x.com"]}}

server:
  transport: streamable-http
  expose: true                 # false serves meaning only, no data
  limits:
    rows: 100
    bytes: 10737418240         # what one query may bill
    budget: 107374182400       # what one caller may bill a day; 0: no cap
    window: 24h
    entries: 500
    size: 1048576
  url: https://mcp.example.com # public base URL; the OAuth issuer
  redirects: []                # client redirect URIs besides loopback
  # Secrets are named, never written: an environment variable or a
  # Secret Manager resource such as projects/p/secrets/name.
  secret: GROUNDWORK_SECRET    # the token signing key
  google: {client: GROUNDWORK_CLIENT, secret: GROUNDWORK_PASSWORD}
  vault:                       # user mode: refresh tokens, sealed
    collection: tokens
    key: projects/example/locations/global/keyRings/gw/cryptoKeys/tokens
  codes: codes                 # spends each authorization code once
  spending: spending           # user mode: each caller's bytes a day
  development: {enabled: false}   # service mode: {principal, enabled}

watch:
  schedule: {default: daily}
  # remote: https://example.com/acme/bundle.git   # push on a branch

evaluation:
  plan: questions/plan.yaml
  questions: questions/families.yaml
  # real: questions/real.yaml  # people's verified questions
  split: {seed: 7}
  endpoints: {}                # by arm; full defaults to server.url
  identities: {}               # e.g. restricted: {name: x@example.com}
  mutations: false             # true runs the mutation self-test
  # archive: gs://example-runs/groundwork   # keep each run's files
  # audits: questions/audits.yaml   # people's audits of dual gold

access:
  mode: user                   # user, group, or service (development)
  cache: 300s
  groups: {}                   # group mode: {group email: account}

deploy:
  project: example
  region: us-central1
  account: groundwork@example.iam.gserviceaccount.com
  worker: worker@example.iam.gserviceaccount.com   # runs the job
  scheduler: scheduler@example.iam.gserviceaccount.com
  number: ""                   # the project number, for IAP
  instances: 10
  groups: []                   # group mode: the group emails granted
  service: groundwork
  job: groundwork-job
  gate:
    holdout: true
    access: true
    refusal: {accuracy: 0.9, wrong: 0.05}
    sensitivity: 0.8           # least share of mutations caught
"""


def write(path: str | os.PathLike[str]) -> None:
    """Writes the starter configuration, refusing to overwrite.

    Args:
        path: Where to write groundwork.yaml.

    Raises:
        groundwork.core.errors.Invalid: A file already exists there,
            or it cannot be written.
    """
    try:
        with pathlib.Path(path).open("x", encoding="utf-8") as file:
            file.write(TEMPLATE)
    except FileExistsError as e:
        raise errors.Invalid(f"{path} already exists") from e
    except OSError as e:
        raise errors.Invalid(f"{path}: {e}") from e
