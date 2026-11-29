"""Brønnøysundregistrene - the identity anchor and the official families.

Open data under NLOD 2.0, no key and no registration. The organisation number is
the stable key for the whole system; every other source in this agent is joined
back to it rather than to a name.

A 404 from an official endpoint is evidence that no record is returned, which is
reported as `not_available`, never as a zero or an empty success.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from ..envelope import Availability, Claim, Evidence, SourceClass
from ..http import Fetcher, Response

BASE = "https://data.brreg.no"
ENTITY = BASE + "/enhetsregisteret/api/enheter/{org}"
SUBUNIT = BASE + "/enhetsregisteret/api/underenheter/{org}"
ROLES = BASE + "/enhetsregisteret/api/enheter/{org}/roller"
GROUP = BASE + "/enhetsregisteret/api/konsernstruktur/{org}"
SUBUNITS = BASE + "/enhetsregisteret/api/underenheter?overordnetEnhet={org}"
SUBUNITS_PAGE_SIZE = 100
# A hospital trust or a city council runs hundreds of registered workplaces.
# Five pages is 500 of them, which covers every entity in the register bar a
# handful, and a list that stops short says so rather than reading as complete.
SUBUNITS_MAX_PAGES = 5
ACCOUNTS = BASE + "/regnskapsregisteret/regnskap/{org}"
ACCOUNT_YEARS = BASE + "/regnskapsregisteret/regnskap/aarsregnskap/kopi/{org}/aar"
ACCOUNT_PDF = BASE + "/regnskapsregisteret/regnskap/aarsregnskap/kopi/{org}/{year}"

LICENCE = "NLOD 2.0 (https://data.norge.no/nlod/en/2.0)"
_JSON = "application/json"

# The annual-account copy endpoint publishes a ~30 starts/minute allowance.
_history_lock = threading.Lock()
_history_last = 0.0


def _reserve_history_slot() -> None:
    global _history_last
    with _history_lock:
        wait = 2.1 - (time.monotonic() - _history_last)
        if wait > 0:
            time.sleep(wait)
        _history_last = time.monotonic()


def _dig(obj: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _evidence(eid: str, resp: Response, source_class: SourceClass,
              *, span: str | None = None, method: str = "json_field",
              reporting_period: str | None = None) -> Evidence:
    return Evidence(
        id=eid,
        source_url=resp.url,
        source_class=source_class,
        retrieved_at=resp.retrieved_at,
        content_sha256=resp.content_sha256,
        http_status=resp.status,
        final_url=resp.final_url or resp.url,
        redirect_chain=resp.redirect_chain,
        claim_span=span,
        extraction_method=method,
        reporting_period=reporting_period,
        licence=LICENCE,
        access_policy="documented open API, no authentication required",
    )


def _state(resp: Response) -> Availability:
    if resp.ok:
        return Availability.AVAILABLE
    if resp.status in {404, 410}:
        return Availability.NOT_AVAILABLE
    if resp.blocked:
        return Availability.BLOCKED
    return Availability.FAILED


def _empty_state(resp: Response) -> Availability:
    """State for a request that succeeded but returned no records.

    An HTTP 200 carrying an empty list means the register was asked and holds
    nothing, which is `not_available`. Reporting it as `available` with a null
    value would be a claim with no content behind it.
    """
    if resp.ok:
        return Availability.NOT_AVAILABLE
    return _state(resp)


def _empty_note(resp: Response, when_empty: str) -> str:
    """The reason a claim carries no value, in words that match its state.

    `_empty_state` returns `blocked` or `failed` when the request did not
    succeed, so a note written for an empty register contradicts the state
    beside it. HAUKERØD HAGE OG SKOG AS published a group-structure claim with
    availability `failed` and the note "no official group relationship
    returned", which tells a reader the register was asked and answered when in
    fact nothing answered at all. A 404 is different: the register did answer,
    and what it said was that it holds no such record.
    """
    if resp.ok or resp.status in {404, 410}:
        return when_empty
    if resp.blocked:
        return (f"the register refused this request (HTTP {resp.status}); nothing was "
                f"read, so this is not a finding that the record is absent")
    return ("the request to the register did not complete"
            + (f" (HTTP {resp.status})" if resp.status else "")
            + "; this is not a finding that the record is absent")


def _json(resp: Response) -> Any:
    try:
        return json.loads(resp.text or resp.body.decode("utf-8", "replace"))
    except Exception:
        return None


class BrregClient:
    """Fetches the six official endpoints and turns them into claims."""

    def __init__(self, fetcher: Fetcher) -> None:
        self.http = fetcher

    def _get(self, url: str, *, history: bool = False, retries: int = 2) -> Response:
        if history:
            _reserve_history_slot()
        return self.http.fetch(url, accept=_JSON, retries=retries)

    # -- identity ---------------------------------------------------------
    def entity(self, org: str) -> tuple[dict[str, Any] | None, Response]:
        """The registered entity, or the subunit when the number names one.

        `/enheter/{org}` answers 404 for a subunit, and subunits are not a rare
        shape: every one of 60 organisation numbers sampled from the Nav
        advertisement index is one, because Nav attaches an advertisement to
        the registered workplace rather than to its parent. Without this
        fallback such a number yields an envelope with no name, no address and
        no industry -- a company we appear to have failed to research, when the
        register describes it perfectly well under another path.
        """
        # The one call every other claim hangs off: a company whose name,
        # address and industry never arrive has nothing to attach a website, a
        # subunit or an advertisement to, so the envelope comes back empty on
        # all five categories at once. It is worth more attempts than a page we
        # merely hoped to read.
        resp = self._get(ENTITY.format(org=org), retries=4)
        if resp.ok:
            return _json(resp), resp
        if resp.status == 404:
            sub = self._get(SUBUNIT.format(org=org), retries=4)
            if sub.ok:
                body = _json(sub)
                if body is not None:
                    body["_signalpost_is_subunit"] = True
                return body, sub
        return None, resp

    def identity_claims(self, org: str, body: dict[str, Any] | None,
                        resp: Response, eid: str) -> tuple[list[Claim], list[Evidence]]:
        ev = [_evidence(eid, resp, SourceClass.OFFICIAL_REGISTRY,
                        span=(body or {}).get("navn"))]
        state = _state(resp)
        if not body:
            return [Claim(field="legal_identity", family="identity", value=None,
                          availability=state, evidence_ids=[eid],
                          note="registry returned no entity record")], ev

        is_subunit = bool(body.get("_signalpost_is_subunit"))
        # A subunit records where it physically is, under its own key; the
        # parent records where the company is registered.
        addr = (body.get("forretningsadresse")
                or body.get("beliggenhetsadresse") or {})
        postal = body.get("postadresse") or {}
        identity = {
            "organisation_number": body.get("organisasjonsnummer"),
            "legal_name": body.get("navn"),
            "legal_form": _dig(body, "organisasjonsform", "kode"),
            "legal_form_label": _dig(body, "organisasjonsform", "beskrivelse"),
            "registered_at": body.get("registreringsdatoEnhetsregisteret"),
            "founded_at": body.get("stiftelsesdato") or body.get("oppstartsdato"),
            "industry": [
                {"code": _dig(body, f"naeringskode{i}", "kode"),
                 "label": _dig(body, f"naeringskode{i}", "beskrivelse")}
                for i in (1, 2, 3) if _dig(body, f"naeringskode{i}", "kode")
            ],
            "sector_code": _dig(body, "institusjonellSektorkode", "kode"),
            "business_address": addr or None,
            "postal_address": postal or None,
            "municipality": addr.get("kommune"),
            "municipality_number": addr.get("kommunenummer"),
            "in_business_register": body.get("registrertIForetaksregisteret"),
            "in_vat_register": body.get("registrertIMvaregisteret"),
            "in_foundation_register": body.get("registrertIStiftelsesregisteret"),
            "in_voluntary_register": body.get("registrertIFrivillighetsregisteret"),
            "language_form": body.get("maalform"),
            "share_capital": body.get("kapital"),
            "part_of_group": body.get("erIKonsern"),
            "parent_organisation_number": body.get("overordnetEnhet"),
            # Labelled, never collapsed. A subunit is a registered workplace of
            # another company: its employees and address are its own, while the
            # accounts, roles and share capital belong to the parent and are
            # not restated here as though they were this unit's.
            "is_subunit": is_subunit or None,
            "registered_employees_here": body.get("antallAnsatte") if is_subunit else None,
        }
        claims = [Claim(field="legal_identity", family="identity", value=identity,
                        availability=Availability.AVAILABLE, evidence_ids=[eid],
                        as_of=resp.retrieved_at)]

        # Operating status is a separate decision-relevant fact.
        claims.append(Claim(
            field="operating_status", family="identity",
            value={
                "bankrupt": body.get("konkurs"),
                "bankruptcy_date": body.get("konkursdato"),
                "under_liquidation": body.get("underAvvikling"),
                "liquidation_date": body.get("underAvviklingDato"),
                "compulsory_liquidation": body.get("underTvangsavviklingEllerTvangsopplosning"),
                # A struck-off company is the one status that outranks every
                # other fact on the page, and the register reports it by
                # answering with a stub: respons_klasse becomes SlettetEnhet
                # and almost every other field disappears. Read as absence,
                # that reads as a company we failed to research rather than one
                # that no longer exists.
                "deregistered": body.get("respons_klasse") == "SlettetEnhet" or None,
                "deregistered_date": body.get("slettedato"),
            },
            availability=Availability.AVAILABLE, evidence_ids=[eid], as_of=resp.retrieved_at))

        # Public brand candidates: historical names are registry-attested aliases.
        aliases = [h.get("navn") for h in (body.get("historiskeNavn") or []) if h.get("navn")]
        claims.append(Claim(
            field="public_brand_aliases", family="identity", value=aliases or None,
            availability=Availability.AVAILABLE if aliases else Availability.NOT_AVAILABLE,
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if aliases else "registry records no former names"))

        # Statutory purpose: an official description of what the company does,
        # present for 96.8% of the universe where a website exists for only 10.9%.
        purpose = body.get("vedtektsfestetFormaal") or []
        text = " ".join(purpose).strip() if isinstance(purpose, list) else str(purpose)
        claims.append(Claim(
            field="stated_purpose", family="identity", value=text or None,
            availability=Availability.AVAILABLE if text else Availability.NOT_AVAILABLE,
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if text else "no statutory purpose recorded"))

        # What the company says it actually does, which is not the same field as
        # the one above. The statutory purpose is the object drafted into the
        # articles of association and reads like one ("contribute to long-term
        # value creation for its owners through various consultancy"); this is
        # the activity the company itself reports to the register, and it is
        # concrete ("property development"). Keeping them apart matters twice:
        # a reader gets the plain answer instead of the legal one, and a company
        # that files an activity but no statutory purpose is no longer served
        # its activity under the heading "statutory purpose", which was not a
        # description of the field it came from.
        activity = body.get("aktivitet") or []
        activity_text = (" ".join(activity).strip() if isinstance(activity, list)
                         else str(activity).strip())
        claims.append(Claim(
            field="registry_activity", family="description", value=activity_text or None,
            availability=Availability.AVAILABLE if activity_text else Availability.NOT_AVAILABLE,
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if activity_text else "registry records no reported activity"))

        # Whether the company has opted out of statutory audit. A filed date is
        # the register stating that these accounts are unaudited, which is a
        # fact about how far the financial figures above can be trusted. No date
        # is not published as "audited": absence here is absence of a record.
        exemption = body.get("fravalgRevisjonDato")
        claims.append(Claim(
            field="audit_exemption", family="financials",
            value={"audit_opted_out": True, "opted_out_at": exemption} if exemption else None,
            availability=Availability.AVAILABLE if exemption else Availability.NOT_AVAILABLE,
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if exemption else "register records no opt-out from statutory audit"))

        # Which accounting year the register has on file. Regnskapsregisteret
        # publishes normalised figures for most filers but not all, so a company
        # can have filed and still return an empty figure set. The register
        # states the year regardless, which answers "has it filed, and for when"
        # without inferring anything from the absence of figures.
        filed_year = body.get("sisteInnsendteAarsregnskap")
        claims.append(Claim(
            field="latest_filing_year", family="financials",
            value={"accounting_year": filed_year} if filed_year else None,
            availability=Availability.AVAILABLE if filed_year else Availability.NOT_AVAILABLE,
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if filed_year
            else "register records no submitted annual accounts for this entity"))

        # Registry-reported contact points. These double as website candidates.
        contact = {
            "website": body.get("hjemmeside") or None,
            "email": body.get("epostadresse") or None,
            "phone": body.get("telefon") or None,
            "mobile": body.get("mobil") or None,
        }
        has_contact = any(contact.values())
        claims.append(Claim(
            field="registry_contact", family="contact", value=contact if has_contact else None,
            availability=Availability.AVAILABLE if has_contact else Availability.NOT_AVAILABLE,
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if has_contact else "registry holds no contact details"))

        employees = body.get("antallAnsatte")
        has_employee_record = bool(body.get("harRegistrertAntallAnsatte"))
        employee_count_known = has_employee_record and employees is not None

        claims.append(Claim(
            field="registered_employees", family="workforce",
            value={"count": employees,
                   "registered_at": body.get("registreringsdatoAntallAnsatteEnhetsregisteret"),
                   "source_register": "NAV Aa-registeret"} if has_employee_record else None,
            availability=(Availability.AVAILABLE if employee_count_known
                          else Availability.NOT_AVAILABLE),
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=(None if employee_count_known else
                  "employee record exists but count is unknown" if has_employee_record else
                  "no employee count registered; this is not a count of zero")))
        return claims, ev

    # -- roles ------------------------------------------------------------
    def roles(self, org: str, eid: str) -> tuple[list[Claim], list[Evidence]]:
        resp = self._get(ROLES.format(org=org))
        ev = [_evidence(eid, resp, SourceClass.OFFICIAL_REGISTRY, method="json_role_groups")]
        body = _json(resp)
        people: list[dict[str, Any]] = []
        for group in (body or {}).get("rollegrupper", []) if isinstance(body, dict) else []:
            for item in group.get("roller", []) or []:
                person = item.get("person") or {}
                unit = item.get("enhet") or {}
                name_parts = (person.get("navn") or {})
                display = " ".join(filter(None, (
                    name_parts.get("fornavn"), name_parts.get("mellomnavn"),
                    name_parts.get("etternavn")))) or unit.get("navn")
                if not display:
                    continue
                people.append({
                    "name": display,
                    "role_code": _dig(item, "type", "kode"),
                    "role": _dig(item, "type", "beskrivelse"),
                    "group_code": _dig(group, "type", "kode"),
                    "group": _dig(group, "type", "beskrivelse"),
                    "is_entity": bool(unit.get("organisasjonsnummer")),
                    "entity_organisation_number": unit.get("organisasjonsnummer"),
                    "resigned": bool(item.get("fratraadt") or item.get("avregistrert")),
                    "last_changed": group.get("sistEndret"),
                })
        # Birth dates are deliberately discarded: only the company-centric role is used.
        active = [p for p in people if not p["resigned"]]
        return [Claim(
            field="leadership", family="leadership", value=active or None,
            availability=Availability.AVAILABLE if active else _empty_state(resp),
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if active else _empty_note(
                resp, "no active registered roles returned"))], ev

    # -- registered workplaces -------------------------------------------
    def subunits(self, org: str, eid: str) -> tuple[list[Claim], list[Evidence]]:
        """Every registered workplace, paged.

        The endpoint caps a page at 100. Read as a single page, OSLO
        UNIVERSITETSSYKEHUS HF came back with exactly 100 workplaces and no sign
        that there were more, which is both an understated location list and a
        hiring miss: Nav keys an advertisement on the workplace, and a workplace
        missing from this list has its advertisement refused as belonging to
        another entity.
        """
        rows: list[dict[str, Any]] = []
        ev: list[Evidence] = []
        resp: Response | None = None
        total: int | None = None
        pages_read = 0
        for page in range(SUBUNITS_MAX_PAGES):
            url = (f"{SUBUNITS.format(org=org)}"
                   f"&size={SUBUNITS_PAGE_SIZE}&page={page}")
            resp = self._get(url)
            if page == 0 or resp.ok:
                ev.append(_evidence(f"{eid}-{page}" if page else eid, resp,
                                    SourceClass.OFFICIAL_REGISTRY,
                                    method="json_embedded_list"))
            if not resp.ok:
                break
            body = _json(resp)
            batch = _dig(body, "_embedded", "underenheter") or []
            rows.extend(batch)
            pages_read += 1
            if total is None:
                total = _dig(body, "page", "totalElements")
            if len(batch) < SUBUNITS_PAGE_SIZE:
                break
        truncated = total is not None and len(rows) < total
        locations = [{
            "organisation_number": r.get("organisasjonsnummer"),
            "name": r.get("navn"),
            "address": r.get("beliggenhetsadresse") or r.get("postadresse"),
            "industry": _dig(r, "naeringskode1", "beskrivelse"),
            "industry_code": _dig(r, "naeringskode1", "kode"),
            "employees": r.get("antallAnsatte") if r.get("harRegistrertAntallAnsatte") else None,
            "website": r.get("hjemmeside") or None,
            "registered_at": r.get("registreringsdatoEnhetsregisteret"),
        } for r in rows]
        eids = [e.id for e in ev]
        if locations and truncated:
            note = (f"{len(locations)} of {total} registered workplaces read over "
                    f"{pages_read} page(s); the register holds more than this "
                    f"agent reads in one run")
        elif locations:
            note = None
        else:
            note = _empty_note(resp, "registry lists no subunits for this entity")
        return [Claim(
            field="registered_workplaces", family="locations", value=locations or None,
            availability=Availability.AVAILABLE if locations else _empty_state(resp),
            evidence_ids=eids, as_of=resp.retrieved_at, note=note)], ev

    # -- group structure --------------------------------------------------
    def group(self, org: str, eid: str) -> tuple[list[Claim], list[Evidence]]:
        resp = self._get(GROUP.format(org=org))
        ev = [_evidence(eid, resp, SourceClass.OFFICIAL_REGISTRY, method="json_group")]
        body = _json(resp) if resp.ok else None
        return [Claim(
            field="group_structure", family="group", value=body or None,
            availability=Availability.AVAILABLE if body else _empty_state(resp),
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if body else _empty_note(
                resp, "no official group relationship returned"))], ev

    # -- annual accounts --------------------------------------------------
    def accounts(self, org: str, eid: str) -> tuple[list[Claim], list[Evidence]]:
        resp = self._get(ACCOUNTS.format(org=org))
        body = _json(resp)
        records = body if isinstance(body, list) else []
        # Regnskapsregisteret returns filings oldest-first. Publishing records[0]
        # as "the latest accounts" would report a stale year for every company, so
        # order explicitly by the end of the reporting period, newest first.
        records = sorted(
            records,
            key=lambda r: str(_dig(r, "regnskapsperiode", "tilDato") or ""),
            reverse=True,
        )
        period = _dig(records[0], "regnskapsperiode", "tilDato") if records else None
        ev = [_evidence(eid, resp, SourceClass.OFFICIAL_ACCOUNTS,
                        method="json_normalised_accounts", reporting_period=period)]
        rows = []
        for item in records[:5]:
            rows.append({
                "record_id": item.get("id"),
                "account_type": item.get("regnskapstype"),
                "period_from": _dig(item, "regnskapsperiode", "fraDato"),
                "period_to": _dig(item, "regnskapsperiode", "tilDato"),
                "currency": item.get("valuta"),
                "revenue": _dig(item, "resultatregnskapResultat", "driftsresultat",
                                "driftsinntekter", "sumDriftsinntekter"),
                "operating_result": _dig(item, "resultatregnskapResultat", "driftsresultat",
                                         "driftsresultat"),
                "profit_before_tax": _dig(item, "resultatregnskapResultat",
                                          "ordinaertResultatFoerSkattekostnad"),
                "annual_result": _dig(item, "resultatregnskapResultat", "aarsresultat"),
                "total_assets": _dig(item, "eiendeler", "sumEiendeler"),
                "equity": _dig(item, "egenkapitalGjeld", "egenkapital", "sumEgenkapital"),
                "total_debt": _dig(item, "egenkapitalGjeld", "gjeldOversikt", "sumGjeld"),
                "audited": item.get("revisjon"),
            })
        # A null figure stays null. Converting it to 0 would fabricate a financial value.
        return [Claim(
            field="annual_accounts", family="financials", value=rows or None,
            availability=Availability.AVAILABLE if rows else _empty_state(resp),
            evidence_ids=[eid], as_of=resp.retrieved_at, reporting_period=period,
            note=None if rows else _empty_note(
                resp, "no normalised annual accounts returned for this entity"))], ev

    def account_history(self, org: str, eid: str) -> tuple[list[Claim], list[Evidence]]:
        resp = self._get(ACCOUNT_YEARS.format(org=org), history=True)
        ev = [_evidence(eid, resp, SourceClass.OFFICIAL_ACCOUNTS, method="json_year_list")]
        body = _json(resp)
        years = sorted({str(y) for y in body if str(y).isdigit()}, reverse=True) if isinstance(body, list) else []
        value = [{"year": y, "filing_copy_url": ACCOUNT_PDF.format(org=org, year=y)} for y in years]
        return [Claim(
            field="annual_account_filings", family="financials", value=value or None,
            availability=Availability.AVAILABLE if value else _empty_state(resp),
            evidence_ids=[eid], as_of=resp.retrieved_at,
            note=None if value else _empty_note(resp, "no filing copies listed"))], ev
