# BeamNG.Earth data

Data files that [BeamNG.Earth](https://github.com/TecnaGamer/BeamNG.Earth) reads at runtime, rebuilt automatically
by this repository's GitHub Actions and served by its GitHub Pages
(`https://tecnagamer.github.io/BeamNG.Earth-data/`).

Each dataset's files are also copied to the project's tile host (Cloudflare R2 behind
`https://tiles.tgforever.net`, `data/<dataset>/<build key>/`, the same paths; `tools/mirror_data.py`), and the
dataset's `manifest.json` on Pages names that copy in its `"data"` field: BeamNG.Earth reads the files there and
falls back to Pages. The OSM road tag archive (`osmtags/`) is on the tile host only, in parts of at most 400 MB that
the manifest's `"parts"` list.

## rail/: OpenStreetMap's railways (weekly)

`rail/<x>/<y>.json.gz` per zoom-7 tile with railways: OpenStreetMap's railway tags by way id (railway, usage,
service, gauge, tracks, electrified, voltage, frequency, maxspeed, bridge, tunnel, ...) and its level crossing and
catenary mast nodes; `rail/manifest.json` says when it was built. BeamNG.Earth joins them to Overture Maps' rail
segments (`server/railtags.py`) to leave out lines not built yet, show disused and abandoned lines worn, use the real
gauge, and give level crossings their gates and lights.

Built every week from the OpenStreetMap planet by `.github/workflows/rail.yml`, with
`tools/build_rail_tags.py` from the BeamNG.Earth repository.

## lanes/: OpenStreetMap's lane-level road tags (weekly)

`lanes/<x>/<y>.json.gz` per zoom-7 tile: the lane tags of every OpenStreetMap highway that has any (turn:lanes,
change:lanes, placement, lanes:forward / backward / both_ways, overtaking, divider, lane_markings, width:lanes, bus /
HOV lanes, ...) by way id. BeamNG.Earth joins them to Overture Maps' road segments (`server/railtags.py` LaneTags) to
paint the road markings lane by lane and give the traffic the same lanes. Built by the same workflow with
`tools/build_lane_tags.py`. Each shard also holds `"xsec"`: the street tags of every drivable highway way with any of
them (parking:*, cycleway:*, busway:*, bus:lanes / psv:lanes, shoulder:*, sidewalk:*:width / :kerb, kerb:height,
width:carriageway, est_width) as one compact table (`keys`, distinct value rows `sets`, delta-coded way `ids`, each
id's row in `set`), for the road system's cross-sections (`--xsec`).

**License:** the data is © OpenStreetMap contributors, available under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). See
https://www.openstreetmap.org/copyright.

## routes/: US road-route membership (weekly)

`routes/manifest.json` describes a gzip-compressed, content-addressed SQLite index
of OpenStreetMap US road-route relations and their way memberships. It preserves
network, reference, modifiers, direction and member roles, including concurrent
routes; it contains no geometry or sign positions. The manifest includes the dated
planet source URL, database SHA-256/size, counts, build time and ODbL attribution.

`tools/build_route_relation_index.py` (by wyo-backroads, data PR #4) reads the same
dated planet selected by the weekly data workflow in one relation-only pass. It
streams the planet without storing it and rejects truncated or empty builds. The
site/mirror steps publish it to Pages and the tile host. A failed route job keeps
the last good build (the deploy reuses its earlier artifact).

Build: `python tools/build_route_relation_index.py PLANET.osm.pbf out/routes`
(also accepts a streamed HTTPS URL on Linux). Tests:
`python -m unittest discover -s tests -v` after installing `osmium==4.3.2`.

**License:** © OpenStreetMap contributors, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/).

## stations/: OpenStreetMap's fuel and charging stations (weekly)

`stations/<x>/<y>.json.gz` per zoom-7 tile: every `amenity=fuel` and `amenity=charging_station` (a node, or a way's
centre) with its name, brand (or operator / network) and, for chargers, `capacity`, and every `man_made=charge_point`
node. BeamNG.Earth's station finder lists them on its world map where no map data is downloaded, and its EV charger
sites take their real charger count and spots from them (`server/railtags.py` StationTags). Built by the same workflow
with `tools/build_station_tags.py`.

**License:** the data is © OpenStreetMap contributors, available under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). See
https://www.openstreetmap.org/copyright.

## fra/: US level crossings (weekly)

`fra/<x>/<y>.json.gz` per zoom-7 tile: the US Federal Railroad Administration's Highway-Rail Crossing Inventory, its
open at-grade crossings as `[lat, lon, kit]` (kit: `gate`, `flash` or `cross`), built by `tools/build_fra_shards.py`.
Public domain (a work of the US government).

## radio-fcc/: US radio stations (weekly)

The licensed AM and FM stations of the US and its territories (call sign, frequency, class, city, power, antenna height
over average terrain, transmitter site), for BeamNG.Earth's radio: `radio-fcc/<date>/<fm|am>_YY_XX.txt` per 10 degree tile
(YY from latitude -90, XX from longitude -180), named with their sizes and SHA-256 in `radio-fcc/manifest.json`. The rows
are those of the Federal Communications Commission's public [FM Query](https://www.fcc.gov/media/radio/fm-query) and
[AM Query](https://www.fcc.gov/media/radio/am-query) (`list=4`), one per station on the air (AM: one per hours of
operation), without the licensee's name. Permits, applications, backup and experimental synchronous transmitters and
foreign stations are left out; a height over average terrain the FCC gives as 0 (not given) is empty;
`tools/build_fcc_radio.py` has the exact rules. Public domain (a work of the US government).

Built by `.github/workflows/radio-fcc.yml` (off until the repository variable `RADIO_FCC` is `on`; by hand any time) and
put on the site by the next run of `rail.yml`, which keeps the pack already on the site when no newer one passes its check.
A build stops when any state's AM or FM list has under 85 % of the rows in `tools/fcc_radio_counts.json` (2026-12-27; when
the lists really shrank, take it anew with `tools/build_fcc_radio.py counts`). 2026-12-27: 4,238 AM and 11,336 FM stations, 8,398 translators, 411
boosters, 2,037 low power stations; 59 tiles, 4.7 MB. (The FCC counted 4,300 / 11,366 / 8,846 with boosters / 2,013 on
2026-06-30.) What the lists do not hold: the antenna's height above ground is empty in every row, and 5,242 rows, most of
them translators, have no height over average terrain.

## lod2/: Germany's measured roofs (static, release "lod2-data")

`lod2/<x>/<y>.npz` per zoom-10 tile: one record per building part from the German states' open LoD2 building models
(`lat`, `lon` int32 in 1e-6 degrees, `code` int16 AdV roof type, `height` and `roof` uint16 decimetres), built by
BeamNG.Earth's `tools/build_lod2_roofs.py` (PR #872, Henner4746). 13 states, 65.3 million records; changed data under
dl-de/by-2-0, dl-de/zero-2.0 and CC BY 4.0, with each state's attribution in `lod2/ATTRIBUTION.md`. The data
workflow unpacks the release's `lod2.tar` into the site.

## deroads/: Germany's surveyed roads (static, release "deroads-data")

`deroads/<x>/<y>.npz` per zoom-10 tile: the German states' official road axes (ATKIS Basis-DLM, from basemap.de's
GeoPackages) with their surveyed width, lane count and surface, built by BeamNG.Earth's `tools/build_de_roads.py`
(PR #1036, Henner4746). All 16 states, 684 shards, 216 MB; under dl-de/by-2-0, dl-de/zero-2.0 and CC BY 4.0, with
each state's attribution in `deroads/ATTRIBUTION.md`. The data workflow unpacks this repo's release `deroads.tar`, or,
until there is one, the release on Henner4746's fork whose SHA-256 the workflow pins.

## dedecks/: Germany's measured bridge decks (static, release "dedecks-data"; shards on the tile host only)

`dedecks/<x>/<y>.npz` per zoom-10 tile: height samples on a 1 m grid along every road bridge, from the German states'
open surface models (DOM, decks included) and terrain models (DGM, decks removed): each sample's position (1e-6
degrees), its DOM height and, for every 4th sample, its DGM height (cm). Built by BeamNG.Earth's
`tools/build_de_decks.py` (PR #1531, Henner4746). 14 states (Thuringia is still being built; Saarland publishes no
open DOM), 663 shards, 641 MB; under dl-de/by-2-0, dl-de/zero-2.0 and CC BY 4.0, with each state's attribution in
`dedecks/ATTRIBUTION.md`. The data workflow unpacks this repo's release `dedecks.tar`, or, until there is one, the
release on Henner4746's fork whose SHA-256 the workflow pins. Before unpacking, `tools/safe_tar.py` lists the tar and
refuses it as a whole unless every entry is a regular file or folder under `dedecks/` (no links, absolute or `../`
paths); then only `dedecks/` is unpacked. The shards are on the tile host only (the manifest's "data"): Pages keeps
`dedecks/manifest.json` and `dedecks/ATTRIBUTION.md`, since the site is over 1 GB already.

## dem/mapterhorn/: Mapterhorn's elevation tiles z0-12 (tile host only, workflow "dem")

[Mapterhorn](https://mapterhorn.com/attribution)'s `planet.pmtiles` (z0-12, terrarium WebP; data from many open
sources, see that page) repacked as it is into packs of 8 x 8 tiles (`server/tilepack.py`) by
`tools/build_mt_packs.py`, under `dem/mapterhorn/<release>/{z}/{px}/{py}.bngp` with `index.bin` (which packs exist)
and `release.json`. Mapterhorn allows storing and redistributing its tiles with attribution; BeamNG.Earth reads them
for zooms 0-12 when `cdn.json` turns `"dem"` -> `"bngmt"` on, and asks tiles.mapterhorn.com only for deeper zooms.

`dem/mapterhorn/archives.json` (workflow "mt-bindings", manual, artifact only) ties each mirror's copy of Mapterhorn's
regional archives (zooms 13+, one per zoom-6 tile) to the release Mapterhorn's `download_urls.json` lists:
`tools/build_mt_bindings.py` (a copy of BeamNG.Earth's builder, run on its `server/` at one pinned commit) reads each
copy whole through MD5 and records its ETag when the MD5 is the listed one; the client reads an archive from a mirror
only `If-Match` that ETag, and asks the tile endpoint for regions without an entry. The list is the pinned copy
`mt/download_urls-0.0.13.json`. `tools/mt_bindings_ci.py` plans the jobs and checks every part and the merged file
(every live entry kept unchanged, the client's cap and parser); the workflow holds no secret and uploads nothing: its
candidate artifact is checked again and uploaded by hand with a conditional PUT (the run's job summary).

## aerial/: 1 m aerial photo packs (tile host only, workflow "aerial"; not built yet)

AVIF 4:4:4 tiles (q60) of zooms 17..14 in packs of 8 x 8 (`server/tilepack.py`) under `aerial/v1/g<gen>/{z}/{px}/{py}.bngp`,
with one coverage file per zoom-6 region (`aerial/v1/cov/<x>/<y>.json`: which zoom-11 cells hold which packs) rebuilt
from per-cell fragments (`aerial/v1/_cells/`). Built by `tools/build_aerial_packs.py` (a pinned copy from BeamNG.Earth)
from openly licensed photos only: USDA NAIP through Microsoft's Planetary Computer (public domain; "USDA Farm
Production and Conservation Business Center"). The prebaked set (US / open-Europe metro areas and main road corridors,
`aerial/sets/*.npz`, from US Census 2020 urban areas, TIGER primary roads, GHSL GHS-SMOD 2020 (CC BY 4.0) and Natural
Earth roads) is built here; other places are built on demand by the project's mini PC. BeamNG.Earth reads them when
`cdn.json` turns `"imagery"` -> `"bngaer"` on. The jobs that build hold no secrets; the upload jobs check each build's
artifact (`tools/aerial_ci.py check`: a pack's header against its path, a cell's fragment against the packs on hand)
before anything goes to the bucket. Maryland's six-inch imagery and other state sets are not used (no verified licence).

## bnwt<FORMAT>/<release>/: prebaked world input tiles (tile host only, workflow "bnwt"; not built yet)

BeamNG.Earth's own z14 input tiles (`server/bnwt.py`: per cell exactly what the server's Overture source gives, one
range read for a block of cells): the archives `base` (water, land use, infrastructure), `transportation`, `buildings`
(ODbL 1.0, `ATTRIBUTION-overture-odbl.txt`) and `places` (CDLA-Permissive-2.0 and its sources' licences,
`ATTRIBUTION-overture-places.txt`, with `Apache-2.0.txt`, `CDLA-Permissive-2.0.txt` and
`Foursquare-OS-Places-NOTICE.txt`, which go with the places), each `<name>.c<CONTENT>.index.json`, a manifest (sizes,
SHA-256s) and its parts (PMTiles v3, at most 400 MB). Built monthly (the 26th, after Overture's release) by BeamNG.Earth's
`tools/build_bnwt.py` at a pinned release tag or commit, in shard jobs without secrets; `tools/bnwt_ci.py` checks every
part against its shard's record before upload, and an archive's index is written last, once all of its shards are up.
The server reads them when `BNGE_BNWT_URL` is `https://tiles.tgforever.net`. Data © OpenStreetMap contributors,
Overture Maps Foundation.

## leaftype/ and watershare/: the winter looks' raster packs (tile host only, workflow "winterpacks")

Two static packs for BeamNG.Earth's white winter ground and bare trees (`README-winterpacks.md`), under
`leaftype/<version>/` and `watershare/<version>/`, each with a `manifest.json` (every file's size and SHA-256)
uploaded last; players read a pack once `cdn.json` has `{"<pack>": {"enabled": true, "version": "<version>"}}`.

- **leaftype**: the evergreen share of the trees and the tree cover at 0.05 degrees (one 7200 x 3600 PNG), from the
  ESA Land Cover CCI 2015 map (v2.0.7, 300 m) and its Product User Guide's plant functional types. ESA Land Cover CCI
  project team; Defourny, P. (2019): ESA Land Cover Climate Change Initiative (Land_Cover_cci): Global Land Cover
  Maps, Version 2.0.7. Centre for Environmental Data Analysis. Used under the Land Cover CCI terms (any use,
  acknowledging the ESA Climate Change Initiative and the Land Cover CCI project).
- **watershare**: the share of water at 0.004 degrees in 2-degree PNG shards, from the JRC Global Surface Water v1.5
  occurrence (30 m, 1984-2024). Source: EC JRC/Google; Pekel et al. (2016), Nature 540, 418-422. Produced under the
  Copernicus Programme, provided free of charge without restriction of use.

## cdn.json "overture": the Overture release players read (daily, workflow "overture")

BeamNG.Earth reads the map data from one Overture release. A build ships its own (`server/overturepick.py`
`RELEASE`), and from the builds with `overturepick.py` on, `cdn.json`'s `{"overture": {"release": "<id>"}}` moves
every player to a newer one at their next app start, once Overture's STAC lists it with a schema that build reads
(older builds ignore the key). The `overture` workflow sets the key only after the release passed every check and
its products are on the tile host:

1. **detect** (daily, or by hand): STAC's latest release, newer than the one served (`cdn.json`'s, else the latest
   published app's own); never backwards.
2. **validate** and **products** (no secrets, read-only): the app's own schema check, the 8-place corpus
   (BeamNG.Earth `tools/portcheck`) online on the served and the new release with the latest published app and with
   dev (every place planned, no errors, per-layer counts within bounds: `tools/overture_appcode.py counts`,
   `tools/overture_ci.py corpus`), the tall index's STAC and the places snapshot.
3. **publish**: the STAC into `tools/` (the tall-building job of `rail.yml` takes the newest), `rail.yml` and
   `bnwt.yml` dispatched, and `overture.json` (release, app tag and commit) on the `candidates` branch. The project's
   mini PC (timer `bnge-overture-candidate`) reads that branch, builds the signed decision archives for that app tag
   with the new release (the signing key never leaves that box) and uploads them, manifest last.
4. **flip** (re-checked daily): only when `tallbld/manifest.json` names the release, the decision archives' manifest
   for the app's version key (computed by the app's own code) answers on the tile host, and the BNWT indexes answer
   if the served release has them: one commit to `cdn.json` that changes only the `overture` key.
5. An issue is opened when a step fails or the gate waits for more than 10 days (one per release and cause).

`dry_run` (by hand) runs every check and builds nothing into the repo. **Rollback:** commit `cdn.json` back to the
previous release (Overture keeps releases about 60 days); don't remove the key while players' builds ship a release
Overture has deleted. Only `tools/overture_ci.py` (standard library) runs in the jobs that can write to this repo;
BeamNG.Earth's code runs only in jobs without secrets and with a read-only token.

## addons.json: the in-game Add-ons page's list (edited by hand)
The add-ons BeamNG.Earth's Add-ons page offers and lets players install (server/addons.py, REGISTRY_URL; read through
raw.githubusercontent.com, not the Pages site, so editing it needs no data build). Every edit reaches players within a
few hours, with no release in between: treat a change here like a release. Only list a repo whose author agreed and
whose files were checked first. A file that can't be read, or whose entries are all invalid, leaves players on the list
bundled with their version; an empty `addons` list takes every add-on off. The format is in BeamNG.Earth's
docs/ADDONS.md.

## Regional CIP updates

After the full CIP archives are published, run **Regional CIP updates** with
the reviewed 40-character BeamNG.Earth commit containing the BCD1 reader and
builder. Both release/build pairs are immutable. Supply each pair as two
space-separated values and the inclusive z14 box as four integers. Start
with a dry run. For example, a Baltimore trial uses the following inputs.

| Input | Value |
| --- | --- |
| old | `2026-11-18.0 4bfd5eeae3886d66` |
| new | `2026-12-16.0 201352aeb0de6437` |
| box | `4696 6234 4716 6254` |
| publish | false |

The job builds up to 16,384 cells and validates the package in a separate
job. Review package size, coverage and the proposed switch entry. Publishing
requires a manual run on main with publish enabled. It uploads the parts to
`cip1/<release>/<build>/delta1/<index SHA-256>/` and writes the index last.
The existing R2 credentials are available only to the upload step.

Verify the published index digest and sample range responses on the tile
host. Enable by reviewing and applying that run's proposed `cip` object in
`cdn.json`. Keep the full build online for ordinary and fallback reads.
Remove `delta` from that object to stop advertising patches. Restore the
previous `build` setting to return to the prior update policy. A dry run
does not upload or activate a package.
