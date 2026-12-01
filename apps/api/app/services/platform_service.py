"""Deterministic platform composer (災害平台建立).

An administrator names the disaster (「115 年 0903 豪雨」) and picks its hazard
types and region; this builds the Platform row and its PlatformModuleConfig
rows. It validates everything against the module registry, always includes the
core modules and pulls in declared dependencies, so a platform can never be
generated in a non-functional shape. No model is involved: hazard types are
suggested from the name by keyword rules and confirmed by a person.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors import mailer
from app.core.config import settings
from app.core.errors import DomainError
from app.db.models import Platform, PlatformModuleConfig
from app.domain.categories import CATEGORIES
from app.domain.hazards import HAZARDS, clean_custom_hazards, detect_hazards, hazard_label
from app.modules import ModuleNotFoundError, registry
from app.modules.scenarios import compose_profile
from app.services import outbox_service
from app.services.cluster_service import policy_from_dict
from app.utils.geo import TAIWAN_CENTER, TOWN_CENTROIDS, centroid_for, mean_point
from app.utils.slug import short_suffix, slugify


class PlatformNotFoundError(DomainError):
    pass


class InvalidSelectionError(DomainError):
    pass


def _unique_slug(db: Session, base: str) -> str:
    slug = slugify(base)
    if db.scalar(select(Platform.id).where(Platform.slug == slug)) is None:
        return slug
    return f"{slug}-{short_suffix()}"


def _slug_base(county: str | None, hazards: list[str], name: str) -> str:
    # ASCII-friendly slug: county romanisation table for the common cases
    roman = {
        "南投縣": "nantou", "花蓮縣": "hualien", "台東縣": "taitung", "屏東縣": "pingtung",
        "高雄市": "kaohsiung", "台南市": "tainan", "嘉義縣": "chiayi", "雲林縣": "yunlin",
        "彰化縣": "changhua", "台中市": "taichung", "苗栗縣": "miaoli", "新竹縣": "hsinchu",
        "桃園市": "taoyuan", "新北市": "newtaipei", "台北市": "taipei", "基隆市": "keelung",
        "宜蘭縣": "yilan",
    }
    parts = [roman.get((county or "").replace("臺", "台"), "")]
    parts += [h for h in hazards[:2]]
    base = "-".join(p for p in parts if p)
    return base or slugify(name)


def resolve_selection(
    *,
    hazards: list[str],
    county: str | None,
    towns: list[str],
    modules: list[str] | None,
    layers: list[str] | None,
) -> tuple[list[str], list[str]]:
    """Validate + complete a module/layer selection. Returns (module_ids,
    layer_keys) in registry order. Unknown ids raise InvalidSelectionError."""
    profile = compose_profile(hazards, county, towns)
    wanted_modules = list(modules) if modules is not None else list(profile.modules)
    wanted_layers = list(layers) if layers is not None else list(profile.layers)

    try:
        registry.validate_ids(wanted_modules)
    except ModuleNotFoundError as exc:
        # which rule failed, not which value was sent
        raise InvalidSelectionError("Unknown module id in the selection") from exc
    for key in wanted_layers:
        if registry.layer_by_key(key) is None:
            raise InvalidSelectionError("Unknown layer key in the selection")

    selected: set[str] = set(wanted_modules) | set(registry.core_ids())
    for key in wanted_layers:
        selected.add(registry.layer_by_key(key).id)  # type: ignore[union-attr]
    # close over dependencies (bounded by registry size)
    changed = True
    while changed:
        changed = False
        for mid in list(selected):
            for dep in registry.require(mid).dependencies:
                if dep not in selected and registry.get(dep) is not None:
                    selected.add(dep)
                    changed = True
    ordered_modules = [m.id for m in registry.all() if m.id in selected]
    ordered_layers = [m.layer_key for m in registry.layers() if m.id in selected and m.layer_key]
    # keep the caller's layer ordering where given (first = drawn first)
    if wanted_layers:
        ordered_layers.sort(key=lambda k: wanted_layers.index(k) if k in wanted_layers else len(wanted_layers))
    return ordered_modules, ordered_layers


# LINE recipients, the bound group and the bind code live in ``configuration`` but
# belong to line_service alone: the platform endpoints neither return them (the
# raw LINE ids stay server-side; the bind code is for manage_line only, see
# GET /line) nor accept them from a client.
_LINE_CONFIG_PREFIX = "line_"


def client_configuration(configuration: dict | None) -> dict:
    """``configuration`` as a console client may read or write it."""
    return {k: v for k, v in (configuration or {}).items() if not str(k).startswith(_LINE_CONFIG_PREFIX)}


def create_platform(
    db: Session,
    *,
    name: str,
    brief: str | None,
    hazards: list[str],
    county: str | None,
    towns: list[str],
    modules: list[str] | None = None,
    layers: list[str] | None = None,
    report_categories: list[str] | None = None,
    cluster_policy: dict | None = None,
    configuration: dict | None = None,
    publish: bool = False,
    source: str = "console",
    slug: str | None = None,
    custom_hazards: list[str] | None = None,
) -> Platform:
    hz = [h for h in hazards if h in HAZARDS]
    named, custom = clean_custom_hazards(custom_hazards)
    hz += [k for k in named if k not in hz]
    if not hz and not custom:
        raise InvalidSelectionError("At least one hazard type is required.")
    module_ids, layer_keys = resolve_selection(
        hazards=hz, county=county, towns=towns, modules=modules, layers=layers
    )
    profile = compose_profile(hz, county, towns, mentioned_categories=report_categories)
    scenario = profile.to_dict()
    if report_categories:
        # human-approved category list wins, but only known categories
        keys = [c for c in report_categories if c in CATEGORIES]
        if keys:
            if "other" not in keys:
                keys.append("other")
            scenario["report_categories"] = [
                {"key": k, "label": CATEGORIES[k].label, "default_severity": CATEGORIES[k].default_severity}
                for k in keys
            ]
    scenario["modules"] = module_ids
    scenario["layers"] = layer_keys

    policy = policy_from_dict(cluster_policy)
    centre = None
    town_points = [centroid_for(county, t) for t in towns]
    town_points = [p for p in town_points if p]
    if town_points:
        centre = mean_point(town_points)
    elif county:
        centre = centroid_for(county)
    centre = centre or TAIWAN_CENTER
    cfg = {
        "cluster_policy": policy.to_dict(),
        "map": {"center": [centre[0], centre[1]], "zoom": 11 if towns else 10},
        **client_configuration(configuration),
        "hazard_labels": [hazard_label(h) for h in hz] + custom,
        "custom_hazards": custom,
    }

    platform = Platform(
        slug=_unique_slug(db, slug) if slug else _unique_slug(db, _slug_base(county, hz, name)),
        name=name,
        brief=brief,
        county=county,
        towns=towns,
        hazards=hz,
        primary_hazard=hz[0] if hz else "generic",
        scenario=scenario,
        status="published" if publish else "draft",
        modules=module_ids,
        layers=layer_keys,
        configuration=cfg,
        center_lat=centre[0],
        center_lon=centre[1],
        published_at=datetime.now(timezone.utc) if publish else None,
    )
    db.add(platform)
    db.flush()

    for mid in module_ids:
        spec = registry.require(mid)
        conf = dict(spec.default_config)
        if mid == "two_report_trigger":
            conf = policy.to_dict()
        db.add(PlatformModuleConfig(
            platform_id=platform.id, module_id=mid, module_type=spec.module_type, enabled=True, config=conf,
        ))
    db.flush()

    outbox_service.enqueue_event(
        db,
        event_type="platform.created",
        aggregate_id=platform.id,
        payload={
            "platform_id": str(platform.id),
            "slug": platform.slug,
            "name": platform.name,
            "hazards": hz,
            "custom_hazards": custom,
            "county": county,
            "modules": module_ids,
            "layers": layer_keys,
            "source": source,
            "published": publish,
        },
    )
    db.commit()
    db.refresh(platform)
    return platform


def preview(*, name: str, hazards: list[str] | None, county: str | None, towns: list[str],
            custom_hazards: list[str] | None = None) -> dict:
    """What a platform for this disaster would contain — before anything is
    written. Hazards not given are suggested from the disaster name."""
    detected = detect_hazards(name or "")
    chosen = [h for h in (hazards if hazards is not None else detected) if h in HAZARDS]
    named, custom = clean_custom_hazards(custom_hazards)
    chosen += [k for k in named if k not in chosen]
    profile = compose_profile(chosen, county, towns)
    return {
        "detected_hazards": detected,
        "hazards": chosen,
        "custom_hazards": custom,
        "hazard_labels": [hazard_label(h) for h in chosen] + custom,
        "report_categories": list(profile.report_categories),
        "layers": list(profile.layers),
        "modules": list(profile.modules),
        "suggested_name": name.strip() if name and name.strip() else "",
    }


def hazard_options() -> list[dict]:
    return [{"key": h.key, "label": h.label} for h in HAZARDS.values()]


def region_options() -> list[dict]:
    return [{"county": c, "towns": sorted(t.keys())} for c, t in TOWN_CENTROIDS.items()]


def set_status(db: Session, platform: Platform, status: str, *, actor: str | None = None) -> Platform:
    if status not in ("draft", "published", "archived"):
        raise InvalidSelectionError("Unknown platform status")
    previous = platform.status
    platform.status = status
    if status == "published" and platform.published_at is None:
        platform.published_at = datetime.now(timezone.utc)
    outbox_service.enqueue_event(
        db, event_type=f"platform.{status}", aggregate_id=platform.id,
        payload={"platform_id": str(platform.id), "slug": platform.slug, "name": platform.name,
                 "from_status": previous, "by": actor},
    )
    db.commit()
    db.refresh(platform)
    return platform


class PlatformDeleteError(DomainError):
    pass


def has_real_data(db: Session, platform: Platform) -> bool:
    """True when the platform holds anything that is not demonstration data:
    a report that did not come from the demo seeder, or a LINE group / person
    bound to it. Such a platform is never removed or emptied automatically."""
    from app.db.models import Report

    cfg = platform.configuration or {}
    if cfg.get("line_group_id") or cfg.get("line_users"):
        return True
    return db.scalar(
        select(Report.id).where(Report.platform_id == platform.id, Report.source != "demo").limit(1)
    ) is not None


def real_report_count(db: Session, platform: Platform) -> int:
    from app.db.models import Report

    return int(db.scalar(select(func.count()).select_from(Report).where(
        Report.platform_id == platform.id, Report.source != "demo")) or 0)


def _photo_paths(db: Session, platform_id: uuid.UUID) -> list:
    from app.db.models import ReportPhoto
    from app.services import media_service

    photos = db.scalars(select(ReportPhoto).where(ReportPhoto.platform_id == platform_id)).all()
    return media_service.stored_paths(photos)


def _unlink(paths: list) -> None:
    from app.services import media_service

    # failures are logged there: the rows are already gone, the file is not
    media_service.remove_files(paths)


def remove_platform(db: Session, platform: Platform, *, actor: str, reason: str) -> str:
    """The one way a platform row is deleted, whoever asks: an audit event
    that outlives the row (event_outbox has no FK), then the row with its
    reports, cases and photo rows, then the photo files. Commits."""
    from app.db.models import IncidentCase, Report

    paths = _photo_paths(db, platform.id)
    slug, name, pid = platform.slug, platform.name, platform.id
    reports = db.scalar(select(func.count()).select_from(Report).where(Report.platform_id == pid)) or 0
    cases = db.scalar(select(func.count()).select_from(IncidentCase).where(IncidentCase.platform_id == pid)) or 0
    outbox_service.enqueue_event(
        db, event_type="platform.deleted", aggregate_id=pid,
        payload={"platform_id": str(pid), "slug": slug, "name": name, "by": actor, "reason": reason,
                 "status": platform.status, "reports": int(reports), "cases": int(cases), "photos": len(paths)},
    )
    db.delete(platform)
    db.commit()
    _unlink(paths)
    return slug


def delete_platform(db: Session, platform: Platform, *, actor: str) -> str:
    """Permanently remove a platform with its reports, cases and photos.

    Only a platform already taken offline (draft / archived) can go, and the
    built-in demo platform is never removed. Photo files are unlinked after the
    rows are gone; the audit event survives (event_outbox has no FK)."""
    if platform.status == "published":
        raise PlatformDeleteError("已發布的平台請先下架再刪除")
    if (platform.configuration or {}).get("demo_key"):
        raise PlatformDeleteError("內建示範平台不可刪除")
    return remove_platform(db, platform, actor=actor, reason="deleted")


def update_configuration(
    db: Session, platform: Platform, *, name: str | None = None, cluster_policy: dict | None = None,
    configuration: dict | None = None, actor: str | None = None,
) -> Platform:
    # ``configuration`` is one JSON document written back as a whole, and
    # line_service writes to it too: lock the row and read it again, or a LINE
    # binding made a moment ago would be overwritten with the copy from before
    db.refresh(platform, with_for_update={"key_share": True})
    changed: list[str] = []
    previous_name = platform.name
    if name and name != platform.name:
        platform.name = name
        changed.append("name")
    cfg = dict(platform.configuration or {})
    if cluster_policy is not None:
        cfg["cluster_policy"] = policy_from_dict(cluster_policy).to_dict()
        changed.append("cluster_policy")
        row = db.scalar(select(PlatformModuleConfig).where(
            PlatformModuleConfig.platform_id == platform.id,
            PlatformModuleConfig.module_id == "two_report_trigger",
        ))
        if row is not None:
            row.config = cfg["cluster_policy"]
    extra = client_configuration(configuration)
    cfg.update(extra)
    changed += [f"configuration.{k}" for k in sorted(extra)]
    platform.configuration = cfg
    payload = {"platform_id": str(platform.id), "cluster_policy": cfg.get("cluster_policy"),
               "changed": changed, "by": actor}
    if "name" in changed:
        payload.update(name=platform.name, previous_name=previous_name)
    outbox_service.enqueue_event(db, event_type="platform.configured", aggregate_id=platform.id, payload=payload)
    db.commit()
    db.refresh(platform)
    return platform


def get_platform(db: Session, platform_id: uuid.UUID) -> Platform | None:
    return db.get(Platform, platform_id)


def require_platform(db: Session, platform_id: uuid.UUID) -> Platform:
    p = db.get(Platform, platform_id)
    if p is None:
        raise PlatformNotFoundError()
    return p


def get_by_slug(db: Session, slug: str, *, published_only: bool = False) -> Platform | None:
    q = select(Platform).where(Platform.slug == slug)
    if published_only:
        q = q.where(Platform.status == "published")
    return db.scalar(q)


def list_platforms(
    db: Session, *, status: str | None = None, limit: int = 50, offset: int = 0
) -> tuple[list[Platform], int]:
    filters = []
    if status:
        filters.append(Platform.status == status)
    total = db.scalar(select(func.count()).select_from(Platform).where(*filters)) or 0
    rows = db.scalars(
        select(Platform).where(*filters).order_by(Platform.created_at.desc()).limit(limit).offset(offset)
    ).all()
    return list(rows), int(total)


def module_configs(db: Session, platform_id: uuid.UUID) -> list[PlatformModuleConfig]:
    return list(db.scalars(
        select(PlatformModuleConfig).where(PlatformModuleConfig.platform_id == platform_id)
    ).all())


def public_config(platform: Platform) -> dict:
    """What the public portal needs to render itself. No internal config."""
    scenario = platform.scenario or {}
    cfg = platform.configuration or {}
    return {
        "id": str(platform.id),
        "slug": platform.slug,
        "name": platform.name,
        "status": platform.status,
        "county": platform.county,
        "towns": platform.towns or [],
        "hazards": platform.hazards or [],
        "hazard_labels": cfg.get("hazard_labels", []),
        "primary_hazard": platform.primary_hazard,
        "report_categories": scenario.get("report_categories", []),
        "reporter_roles": scenario.get("reporter_roles", []),
        "modules": platform.modules or [],
        "layers": platform.layers or [],
        "map": cfg.get("map", {"center": [platform.center_lat, platform.center_lon], "zoom": 10}),
        "cluster_policy": {
            # the rule itself is public information (transparency), not PII
            "required_unique_reporters": (cfg.get("cluster_policy") or {}).get("required_unique_reporters"),
            "radius_meters": (cfg.get("cluster_policy") or {}).get("radius_meters"),
            "time_window_minutes": (cfg.get("cluster_policy") or {}).get("time_window_minutes"),
        },
        "contacts": cfg.get("contacts", [
            {"name": "消防救護", "phone": "119"},
            {"name": "警察", "phone": "110"},
            {"name": "災害通報專線", "phone": "1991"},
        ]),
        "published_at": platform.published_at.isoformat() if platform.published_at else None,
        # the report form offers progress e-mails only when they can be sent
        "email_notifications": mailer.is_configured(),
    }


PRUNE_ACTOR = "系統（示範模式整理生成平台）"


def prune_generated(db: Session, *, keep: int | None = None, protect: set[uuid.UUID] | None = None,
                    actor: str | None = None) -> list[str]:
    """Keep the workspace clean between demonstrations (DEMO_MODE only).

    Of the platforms the generator produced, only the newest ``keep`` stay.
    Never touched, whatever the numbers say:
      - the built-in 南投 demo platform (the one carrying a ``demo_key``);
      - any platform holding a report that is not demonstration data, or with
        a LINE group / person bound to it (``has_real_data``) — a platform a
        county has started to use is not disposable just because the demo
        switch is still on — and any platform something is being written to at
        that moment;
      - the platforms in ``protect`` (the one the request just created).
    ``keep`` None takes DEMO_KEEP_GENERATED, where 0 or less means "keep all";
    an explicit ``keep=0`` (POST /v1/platforms/prune) removes every disposable
    one. Each removal goes through ``remove_platform``: audit event and photo
    files included. Returns the slugs that were removed.
    """
    if not settings.DEMO_MODE:
        return []
    if keep is None:
        limit = settings.DEMO_KEEP_GENERATED
        if limit <= 0:
            return []
    else:
        limit = max(0, keep)
    protect = protect or set()
    rows = list(db.scalars(select(Platform).order_by(Platform.created_at.desc())).all())
    generated = [p for p in rows if not (p.configuration or {}).get("demo_key")]
    # the newest ``limit`` generated platforms stay — the ones just created
    # first, whatever the database clock says about creation order
    generated.sort(key=lambda p: p.id not in protect)
    removed: list[str] = []
    for pid in [p.id for p in generated[limit:] if p.id not in protect]:
        # The row lock conflicts with the foreign-key lock of every insert that
        # refers to the platform. Somebody is storing a report (or binding LINE)
        # this very moment → the row is busy → the platform is in use, skip it.
        # Otherwise nothing can be added until remove_platform commits, so what
        # has_real_data says below is still true when the row goes.
        p = db.scalar(select(Platform).where(Platform.id == pid).with_for_update(skip_locked=True)
                      .execution_options(populate_existing=True))
        if p is None or has_real_data(db, p):
            db.rollback()  # releases the row
            continue
        removed.append(remove_platform(db, p, actor=actor or PRUNE_ACTOR, reason="demo_prune"))
    return removed
