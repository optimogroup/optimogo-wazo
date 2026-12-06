# Installing the OptimoGo dird backend

Target verified on `pbx.local.optimo.group`: Debian 12 (bookworm),
**wazo-dird 26.05**, **wazo-plugind 26.04**, system Python 3.11.

## 1. Install the plugin (per PBX)

### Option A — via wazo-plugind (recommended, packaged)
The repo ships a `wazo/plugin.yml` (`namespace: optimo`, `name: wazo-dird-optimogo`,
`plugin_format_version: 2`) and an executable `wazo/rules`. wazo-plugind builds a
`.deb` (`wazo-plugind-wazo-dird-optimogo-optimo`) and runs `wazo/rules install`,
which `pip3 install`s the package into the system Python and restarts `wazo-dird`.

Install from a git URL via the plugind API (token from `wazo-auth`):

    curl -sk -X POST https://pbx.local.optimo.group/api/plugind/0.2/plugins \
      -H "X-Auth-Token: $TOKEN" -H 'Content-Type: application/json' \
      -d '{"method": "git", "options": {"url": "<repo-url>", "ref": "main"}}'

Poll progress on the returned `uuid` (`GET /api/plugind/0.2/plugins/<uuid>`), or
watch `journalctl -u wazo-plugind`.

`wazo/rules install` also drops `etc/wazo-dird/conf.d/50-wazo-dird-optimogo.yml`
into `/etc/wazo-dird/conf.d/`, which **enables both dird plugins** this package
provides:
- `enabled_plugins.backends.optimogo` — the source backend (lookup logic). Without
  it, `GET /0.1/backends` (which drives the wazo-ui menu) omits optimogo, since it
  returns only `enabled ∩ installed` backends.
- `enabled_plugins.views.optimogo_backend` — the HTTP view that registers
  `/backends/optimogo/sources` CRUD. Without it, **creating a source 404s** (via
  the dird API *or* wazo-ui).

xivo's config ChainMap deep-merges the drop-in, so the stock backends/views stay
enabled. (This plugin therefore ships three pieces: a dird **backend**, a dird
**view**, and a wazo-ui **form**.)

### Option B — manual install (testing, no plugind)
On the PBX, from a checkout of this repo:

    sudo pip3 install --break-system-packages --no-deps .
    sudo install -m 644 etc/wazo-dird/conf.d/50-wazo-dird-optimogo.yml /etc/wazo-dird/conf.d/
    sudo systemctl restart wazo-dird

### Post-install health check (and rollback)
    systemctl is-active wazo-dird           # must print 'active'
    python3 -c "from importlib.metadata import entry_points as e; \
      print('optimogo' in {x.name for x in e(group='wazo_dird.backends')})"   # must print True
Roll back on failure:
    # plugind:  curl -sk -X DELETE .../api/plugind/0.2/plugins/optimo/wazo-dird-optimogo -H "X-Auth-Token: $TOKEN"
    # manual:   sudo pip3 uninstall -y wazo-dird-optimogo && sudo systemctl restart wazo-dird

> Reminder: restarting `wazo-dird` briefly interrupts caller-ID lookups — install
> in a low-traffic window.

## 2. Create the source (per tenant)
POST to wazo-dird with the tenant's config and `Wazo-Tenant` header:

    POST /api/dird/0.1/backends/optimogo/sources
    Wazo-Tenant: <tenant-uuid>
    {
      "name": "optimogo",
      "lookup_url": "https://api.optimogo.com.au/api/wazo/dird/<tenant_schema>",
      "api_key": "<per-tenant-bearer-key>"
    }

Optional keys (defaults in spec §3.3): `connect_timeout` (0.4), `read_timeout`
(0.8), `cache_ttl` (60), `negative_cache_ttl` (30), `cache_max_entries` (5000),
`breaker_failure_threshold` (5), `breaker_cooldown` (30), `ambiguous_prefix`
("Maybe: "), `search_min_term_length` (3), `search_max_term_length` (64),
`search_limit` (25), `verify_certificate` (true).

## 3. Bind the source to profiles
- Add `optimogo` to the tenant's **reverse** profile (handset caller ID) and a
  **lookup** profile (directory search) via the dird profiles API
  (`/api/dird/0.1/profiles`).
- Confirm the reverse profile's **display** maps `display_name` to the handset
  name field. The handset caller-ID path is resolved pre-ring by the
  `callerid_forphones` AGI querying wazo-dird's reverse service.

## Web admin UI (wazo-ui)
This package also ships a **wazo-ui plugin** (`optimogo_source`), so the source is
fully configurable from the web UI. `wazo/rules install` installs the wazo-ui
conf.d drop-in (`enabled_plugins.optimogo_source: true`) and restarts `wazo-ui`.

Once installed, **Directory → Sources → Add → OptimoGo** renders a form with a
main tab (**Lookup URL**, **API key**) and an **Advanced** tab (timeouts, cache,
breaker, ambiguous prefix, search bounds, TLS verification — pre-filled with the
backend defaults). Submitting it creates the source through wazo-ui's generic
dird path (`POST /0.1/backends/optimogo/sources`).

You can still provision via the **dird REST API** (§2) instead if you prefer.

Note: the **Verify TLS certificate** checkbox follows wazo-ui's standard boolean
handling — to set it to *false* (emergency diagnostics only) use the dird API.

Design: `docs/superpowers/specs/2026-06-16-wazo-ui-optimogo-source-form-design.md`.

## 4. Teardown order (uninstall / disconnect)
1. **Unbind** `optimogo` from all profiles (reverse + lookup) first.
2. **Delete** the source (`DELETE /api/dird/0.1/backends/optimogo/sources/<uuid>`) —
   removes the stored `api_key`.
3. **Uninstall** the plugin (plugind DELETE, or `pip3 uninstall`). `wazo/rules
   uninstall` removes the package and restarts dird.

## 5. Key rotation (no outage)
Rotate on OptimoGo first (the endpoint accepts current + previous key), then
update the source `api_key` via the sources API. The plugin logs repeated
401/403 at ERROR; the alert itself is raised OptimoGo-side.

## Notes for a staging validation pass
- Confirm `debian_depends: [wazo-dird]` survives into the generated package
  control (the metadata schema EXCLUDEs it from the validated dict; it is
  belt-and-suspenders since wazo-dird must already be present).
- Confirm `wazo/rules install` runs cleanly under the generated postinst on a
  staging PBX before using on production.
