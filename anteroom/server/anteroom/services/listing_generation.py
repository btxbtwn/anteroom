"""Background listing generation that survives client disconnects."""

from __future__ import annotations

import asyncio
import copy
import logging
import time

from anteroom.database import in_worker_session
from anteroom.repositories.queries import ConversationRepo, RevisionConflict
from anteroom.services import activity, generation_timing, live_trace, model_slots, model_usage
from anteroom.services.background_tasks import TaskLeaseExpired, TaskStopped
from anteroom.services.brave_search import item_fields
from anteroom.services.chat_prompts import (
    listing_generation_messages,
    load_skill_rules,
)
from anteroom.services.user_settings import generation_comps_enabled
from anteroom.services.comp_research import (
    comps_search_available,
    comps_setup_note,
    research_comps_for_fields,
    research_sold_comps,
)
from anteroom.services.listing_generate import (
    PhotoAnalysisError,
    analysis_with_photo_count,
    analyze_photos_with_tag_retry,
    extract_listing_json,
    generation_reading,
    listing_save_summary,
    notes_fingerprint,
    persist_generated_listing_with_repair,
    photo_analysis_failure,
    photo_fingerprint,
    quick_identity_read,
    require_photo_analysis,
)
from anteroom.services.generation_schema import (
    prepare_generation_schema,
)
from anteroom.services.streaming import (
    GenerationRun,
    await_with_pulses,
    generation_discarded,
    generation_is_current,
    iter_with_keepalives,
    spawn,
    sse_data,
    sse_event,
    sse_for_stream_item,
)

log = logging.getLogger("anteroom.chat")


def _brand(fields: dict[str, str]) -> str:
    return " ".join(str(fields.get("brand") or "").split()).casefold()


def _early_comps_fields(fields: dict[str, str]) -> dict[str, str] | None:
    """Identity good enough to search comps on: a brand and what the item is."""
    if _brand(fields) and (fields.get("category") or fields.get("style")):
        return fields
    return None


async def _identify_item(vision_provider, paths: list[str], notes: str) -> dict[str, str]:
    """The quick identity read, as an agent; empty (never raises) when it fails."""
    async with live_trace.agent("identity", "Identify item") as agent:
        try:
            async with model_slots.slot():
                fields = await quick_identity_read(vision_provider, paths, notes)
        except Exception as exc:  # noqa: BLE001 - comps then wait for the full read
            log.info("quick identity read failed: %s", exc)
            fields = {}
        if _early_comps_fields(fields):
            agent.result(" · ".join(v for k in ("brand", "category", "size") if (v := fields.get(k))))
        else:
            agent.result("Comps wait for the full photo read")
        return fields


def _post(db, conv_id: str, role: str, text: str, **kwargs) -> str:
    return str(ConversationRepo(db).add_message(conv_id, role, text, **kwargs).id)


def _set_draft(db, conv_id: str) -> None:
    ConversationRepo(db).update_status(conv_id, "draft")


def _current_revision_id(db, conv_id: str) -> str | None:
    return ConversationRepo(db).current_revision_id(conv_id)


def _photos_fingerprint(db, conv_id: str) -> str:
    return photo_fingerprint(ConversationRepo(db).get_photos(conv_id))


# The step after the stream ends: native marketplace fields, Etsy and the summary.
# Generation is not finished until it is (``mcp_generation_tools.generation_state``).
FINISHING_LABEL = "Preparing marketplace fields…"


async def run_listing_generation(
    run: GenerationRun,
    *,
    conv_id: str,
    provider,
    vision_provider,
    vision_name: str,
    vision_model: str,
    notes: str,
    item_details: str,
    seller_answers: str,
    paths: list[str],
    photo_count: int,
    analysis_fingerprint: str,
) -> None:
    """Analyze photos, pick categories, stream the listing, and save it.

    Every database step runs in a short session of its own on a worker thread
    (``in_worker_session``): nothing here queries on the event loop, and no
    connection is held while a model, comps search or marketplace answers.
    """
    calls = model_usage.bind()
    agents_run = activity.begin_agents(conv_id)

    def trace(kind: str, text: str) -> None:
        if kind == "agent":
            activity.record_agent(conv_id, agents_run, text)
        run.publish(sse_event(kind, text))

    # Photo analysis and comps research report their reasoning and searches
    # through this, so the chat can show them before their cards land.
    live_trace.bind(trace)
    model_slots.bind()
    run.publish(sse_event("status", "Analyzing photos…"))
    full_text = ""
    prompt_analysis: str | None = None
    expected_revision_id: str | None = None
    child_tasks: list[asyncio.Task] = []
    run_started = time.monotonic()
    stage_started = run_started
    timings: dict[str, float] = {}

    def still_current() -> bool:
        # Clear/Regenerate wipe the chat while this run is still unwinding.
        if generation_is_current(conv_id, run):
            return True
        raise asyncio.CancelledError()

    def mark(stage: str) -> None:
        """Wall time since the previous mark."""
        nonlocal stage_started
        now = time.monotonic()
        timings[stage] = round(now - stage_started, 2)
        stage_started = now

    timing_saved = False
    timing_id: str | None = None

    async def save_timings(outcome: str) -> str | None:
        """Record the run once: a failure after it was saved as done is not a second run."""
        nonlocal timing_saved
        if timing_saved:
            return None
        timing_saved = True
        return await asyncio.to_thread(
            generation_timing.record_run,
            conv_id, timings, total_sec=time.monotonic() - run_started, outcome=outcome, calls=calls,
        )

    async def add_stages(outcome: str) -> None:
        if timing_id is not None:
            await asyncio.to_thread(
                generation_timing.add_stages,
                timing_id, timings, total_sec=time.monotonic() - run_started, outcome=outcome, calls=calls,
            )

    async def timed(stage: str, coro):
        """A side-by-side stage's own duration."""
        started = time.monotonic()
        try:
            return await coro
        finally:
            timings[stage] = round(time.monotonic() - started, 2)

    # Comps are an opt-in: with the setting off, no comps search or quick
    # identity read starts, and no setup note is posted.
    comps_wanted = await asyncio.to_thread(generation_comps_enabled)
    comps_on = comps_wanted and comps_search_available()
    comps_task: asyncio.Task | None = None
    comps_brand = ""

    def start_comps(coro, brand: str) -> None:
        nonlocal comps_task, comps_brand
        comps_task = asyncio.create_task(timed("sold_comps", coro))
        comps_brand = brand
        child_tasks.append(comps_task)

    try:
        evidence: dict = {}
        history = await in_worker_session(lambda db: ConversationRepo(db).get_messages(conv_id))
        # A retry or Regenerate with the same photos and Item Details reuses the reading.
        reading = generation_reading(history, photos=analysis_fingerprint, notes=notes)
        existing = reading.text.strip() if reading else None
        if existing:
            analysis_text = existing
        else:
            async def read_photos():
                async with model_slots.slot():
                    return await analyze_photos_with_tag_retry(
                        vision_provider,
                        paths,
                        notes=item_details,
                    )

            analysis_task = asyncio.create_task(read_photos())
            child_tasks.append(analysis_task)
            # Comps only need to know what the item is. A quick read of a few
            # small photos answers that well before the full analysis does, so
            # comps can start beside it rather than after it.
            identity_task = None
            if comps_on:
                identity_task = asyncio.create_task(
                    timed("identity_read", _identify_item(vision_provider, paths, item_details))
                )
                child_tasks.append(identity_task)
            while not analysis_task.done():
                waiting = {analysis_task, *([identity_task] if identity_task and not identity_task.done() else [])}
                await asyncio.wait(waiting, timeout=3.0, return_when=asyncio.FIRST_COMPLETED)
                run.pulse()
                if identity_task is not None and identity_task.done() and comps_task is None:
                    fields = _early_comps_fields(identity_task.result() if not identity_task.cancelled() else {})
                    if fields:
                        start_comps(research_comps_for_fields(fields), _brand(fields))
                    identity_task = None
            if identity_task is not None and not identity_task.done():
                identity_task.cancel()
            try:
                result = analysis_task.result()
                evidence, analysis_text = require_photo_analysis(result)
            except PhotoAnalysisError:
                raise
            except Exception as exc:
                raise photo_analysis_failure(exc) from exc
            prompt_analysis = analysis_with_photo_count(photo_count, analysis_text)
            still_current()
            analysis_message_id = await in_worker_session(lambda db: _post(
                db, conv_id, "system", analysis_text, provider=vision_name, model=vision_model,
                photo_fingerprint=analysis_fingerprint, notes_fingerprint=notes_fingerprint(notes),
            ))
            run.publish(sse_event("posted", analysis_message_id))

        if existing:
            prompt_analysis = analysis_with_photo_count(photo_count, analysis_text)

        assert prompt_analysis is not None
        mark("photo_analysis")
        listing_rules = await asyncio.to_thread(
            load_skill_rules, f"{prompt_analysis}\n{item_details}",
        )

        if comps_task is not None and comps_brand != _brand(item_fields(prompt_analysis, evidence)):
            # The full read named a different brand than the quick one: comps
            # searched for the wrong item, so search again on the full read.
            log.info("quick identity disagreed with photo analysis for %s; restarting comps", conv_id)
            comps_task.cancel()
            comps_task = None

        if comps_on:
            run.publish(sse_event("status", "Identifying category and looking up comps…"))
        else:
            run.publish(sse_event("status", "Choosing marketplace categories…"))

        async def choose_categories():
            async with live_trace.agent("categories", "Categories") as agent:
                def on_status(message: str) -> None:
                    run.publish(sse_event("status", message))
                    agent.update(message)

                seed = await prepare_generation_schema(
                    conv_id,
                    provider,
                    prompt_analysis + "\nSeller answers:\n" + seller_answers,
                    notes,
                    on_status=on_status,
                )
                if isinstance(seed, dict) and seed.get("category_path"):
                    agent.result(str(seed["category_path"]).split(">")[-1].strip())
                return seed

        schema_task = asyncio.create_task(timed("categories", choose_categories()))
        child_tasks.append(schema_task)
        comps_text = ""
        if comps_on:
            if comps_task is None:
                start_comps(research_sold_comps(prompt_analysis, evidence), "")
        elif comps_wanted:
            # Nothing connected can search. Surface that in chat so the SOLD
            # COMPS card does not silently disappear.
            comps_text = comps_setup_note()

        pending = {schema_task, *([comps_task] if comps_task else [])}
        while pending:
            _done, pending = await asyncio.wait(pending, timeout=10.0, return_when=asyncio.FIRST_COMPLETED)
            run.pulse()
        mark("categories_and_comps")
        schema_task.result()
        from anteroom.services.native_field_fill import prepare_generation_forms

        native_forms = await timed("native_forms", prepare_generation_forms(
            conv_id, provider, evidence=f"{prompt_analysis}\n{item_details}"))
        if comps_task is not None:
            comps_text = comps_task.result() or ""
        if comps_text:
            still_current()
            comps_message_id = await in_worker_session(lambda db: _post(
                db, conv_id, "system", comps_text, provider="web-search", model="web-search",
            ))
            run.publish(sse_event("posted", comps_message_id))

        def prompt(db):
            messages = listing_generation_messages(
                listing_rules,
                item_details,
                prompt_analysis,
                db,
                conv_id,
                comps_text,
                photo_count=photo_count,
                native_forms=native_forms,
            )
            return messages, _current_revision_id(db, conv_id) or ""

        messages, expected_revision_id = await in_worker_session(prompt)
        run.publish(sse_event("status", "thinking"))

        from anteroom.services.option_lookup import OptionCatalog, chat_with_options

        async for item in iter_with_keepalives(chat_with_options(provider, messages, OptionCatalog(native_forms))):
            if item is None:
                run.pulse()
                continue
            payload, content = sse_for_stream_item(item)
            if content:
                full_text += content
            if payload:
                run.publish(payload)

        mark("listing_stream")
        if not full_text.strip() or full_text.lstrip().lower().startswith("error:"):
            raise RuntimeError(full_text.strip() or "Listing generation returned no text")
        if not extract_listing_json(full_text):
            run.publish(sse_event("status", "Repairing listing JSON…"))
        needed_repair = not extract_listing_json(full_text)
        still_current()
        if await in_worker_session(_photos_fingerprint, conv_id) != analysis_fingerprint:
            raise RuntimeError("Photos changed during generation. Generate again to read the current photos.")
        run.publish(sse_event("status", "Filling required fields…"))
        listing = await await_with_pulses(
            run,
            persist_generated_listing_with_repair(
                conv_id, full_text, provider, final_announce=False,
                expected_revision_id=expected_revision_id,
                expected_photo_fingerprint=analysis_fingerprint,
            ),
            child_tasks,
        )
        mark("repair_and_finalize")
        log.info(
            "generation timing conv=%s total=%.2fs %s",
            conv_id,
            time.monotonic() - run_started,
            " ".join(f"{stage}={seconds}s" for stage, seconds in timings.items()),
        )
        timing_id = await save_timings("preparing")
        await in_worker_session(_set_draft, conv_id)
        finish_revision_id = await in_worker_session(_current_revision_id, conv_id) if listing else None
        run.publish("data: [DONE]\n\n")
        if listing:
            evidence_text = "\n\n".join(
                part for part in (prompt_analysis, item_details, comps_text) if part
            )
            # Registered before [DONE] reaches the client, so chat stays busy until it ends.
            activity.track_task(conv_id, FINISHING_LABEL, spawn(_finish_generation_background(
                conv_id,
                listing,
                evidence=evidence_text,
                review_evidence="\n\n".join(part for part in (prompt_analysis, item_details) if part),
                review_notes=notes_fingerprint(notes),
                provider=provider,
                repaired=needed_repair,
                timing_id=timing_id,
                run_started=run_started,
                agents_run=agents_run,
                expected_revision_id=finish_revision_id,
                expected_photo_fingerprint=analysis_fingerprint,
            )))
    except asyncio.CancelledError:
        log.warning("listing generation cancelled for %s; saving any completed text", conv_id)
        for task in child_tasks:
            if not task.done():
                task.cancel()
        await save_timings("cancelled")
        await add_stages("cancelled")
        # Clear/Regenerate discarded this run; saving now would write the old
        # listing into the wiped conversation.
        if (
            not generation_discarded(conv_id, run)
            and expected_revision_id is not None
            and full_text.strip()
            and not full_text.lstrip().lower().startswith("error:")
        ):
            try:
                await persist_generated_listing_with_repair(
                    conv_id, full_text, provider,
                    expected_revision_id=expected_revision_id,
                    expected_photo_fingerprint=analysis_fingerprint,
                )
            except TaskLeaseExpired:
                log.warning("cancelled listing %s no longer owns its task lease; skipping cleanup", conv_id)
                raise asyncio.CancelledError() from None
            except Exception:
                log.exception("failed to persist cancelled listing for %s", conv_id)
        try:
            await in_worker_session(_set_draft, conv_id)
        except TaskLeaseExpired:
            log.warning("skipped cancelled listing status reset for %s after its task lease ended", conv_id)
        except Exception:
            log.exception("failed to reset status after cancelled listing for %s", conv_id)
        raise
    except Exception as e:
        await save_timings("failed")
        await add_stages("failed")
        message = str(e).strip() or type(e).__name__
        if isinstance(e, TimeoutError) and not str(e).strip():
            stage = (run.last_status or "").strip()
            if stage:
                message = (
                    f"Timed out during “{stage}”. Retry generate."
                )
            else:
                message = (
                    "Timed out while generating the listing. Retry generate."
                )
        if isinstance(e, PhotoAnalysisError) and e.logged:
            # photo_analysis_failure already emitted the single operator ERROR log.
            log.info("listing generation failed for %s: %s", conv_id, message)
        else:
            log.error("listing generation failed for %s: %s", conv_id, message)
        run.error = message
        try:
            run.publish(sse_data(f"Error: {message}"))
            await in_worker_session(lambda db: _post(db, conv_id, "system", message, provider="system", model=""))
            run.publish("data: [DONE]\n\n")
            await in_worker_session(_set_draft, conv_id)
        except Exception:
            log.exception("failed to report listing generation error for %s", conv_id)
    finally:
        for task in child_tasks:
            if not task.done():
                task.cancel()


def _finish_inputs(db, conv_id: str, expected_revision_id: str | None) -> str | None:
    """The photos' fingerprint, or None when the listing changed since generation saved it."""
    if expected_revision_id is not None and _current_revision_id(db, conv_id) != expected_revision_id:
        return None
    return _photos_fingerprint(db, conv_id)


def _finish_summary(db, conv_id: str, listing: dict, repaired: bool, expected_photo_fingerprint: str) -> None:
    if _photos_fingerprint(db, conv_id) != expected_photo_fingerprint:
        raise RevisionConflict("Photos changed while preparing marketplace fields")
    ConversationRepo(db).add_message(
        conv_id,
        "system",
        listing_save_summary(db, conv_id, listing, repaired=repaired),
        provider="system",
        model="",
    )


async def _finish_generation_background(
    conv_id: str,
    listing: dict,
    *,
    evidence: str,
    provider,
    review_evidence: str = "",
    review_notes: str = "",
    repaired: bool = False,
    timing_id: str | None = None,
    run_started: float | None = None,
    agents_run: int = 0,
    expected_revision_id: str | None = None,
    expected_photo_fingerprint: str | None = None,
) -> None:
    """Fill remaining discovered fields after the generate stream ends.

    Generation reads category/schema data and stops at a saved Studio listing.
    Labels, photos and draft writes wait for the seller to press Send/Update.

    The stream has closed by now, so agents here reach the chat through
    activity polling (``GET /activity`` → ``agents``) instead of SSE.
    """
    live_trace.bind(
        lambda kind, text: activity.record_agent(conv_id, agents_run, text) if kind == "agent" else None
    )
    model_slots.bind()
    finish_started = time.monotonic()
    outcome = "superseded"
    stages: dict[str, float] = {}

    async def timed(stage: str, coro):
        started = time.monotonic()
        try:
            return await coro
        finally:
            stages[stage] = round(time.monotonic() - started, 2)

    try:
        fingerprint = await in_worker_session(_finish_inputs, conv_id, expected_revision_id)
        if fingerprint is None:
            return
        current = dict(listing) if isinstance(listing, dict) else {}
        photos: str = fingerprint if expected_photo_fingerprint is None else expected_photo_fingerprint

        async def check_photos() -> None:
            if await in_worker_session(_photos_fingerprint, conv_id) != photos:
                raise RevisionConflict("Photos changed while preparing marketplace fields")

        await check_photos()

        async def fill_native():
            from anteroom.services.listing_provider import managed_task_provider
            from anteroom.services.marketplaces import get_selected_marketplaces
            from anteroom.services.native_field_fill import fill_etsy_attributes, fill_native_fields

            fill_provider = await asyncio.to_thread(managed_task_provider, "field_edit") or provider
            async with live_trace.agent("native-fields", "Marketplace category fields") as agent, model_slots.slot():
                filled = await fill_native_fields(conv_id, fill_provider, evidence=evidence,
                                                  expected_photo_fingerprint=photos)
                selected = await asyncio.to_thread(get_selected_marketplaces)
                await check_photos()
                if "etsy" in selected:
                    filled = await fill_etsy_attributes(conv_id, fill_provider, evidence=evidence,
                                                          photos=photos) or filled
                agent.result("Filled category fields" if filled else "No category fields to fill")
                return filled

        await check_photos()
        native = await timed("native_fields", fill_native())
        if native is not None:
            current = native
        from anteroom.services.jev_review import review_generation

        reviewed = await review_generation(conv_id, review_evidence, photos, current, review_notes)
        if reviewed is not None:
            current = reviewed
        from anteroom.services.listing_generate import _validation_blockers

        outcome = "incomplete" if _validation_blockers(copy.deepcopy(current)) else "done"
        # Posted only now: said before the fill, it reported fields as empty
        # and "Send when ready" while chat was still filling them.
        await in_worker_session(
            _finish_summary, conv_id, copy.deepcopy(current), repaired, photos,
        )
    except RevisionConflict:
        outcome = "superseded"
        log.info("discarding stale generation finish for %s", conv_id)
    except TaskStopped:
        # The seller cancelled: an expected end. The draft keeps its saved state,
        # and this task may no longer write to it.
        outcome = "cancelled"
        log.info("generation finish for %s stopped by a cancel", conv_id)
    except TaskLeaseExpired:
        log.warning("generation finish for %s lost its task lease; leaving the draft as saved", conv_id)
    except Exception:
        outcome = "failed"
        log.exception("post-generate finish failed for %s", conv_id)
        try:
            await in_worker_session(lambda db: _post(
                db,
                conv_id,
                "system",
                "Listing saved, but finishing discovered fields failed. Retry generate.",
                provider="system",
                model="",
            ))
        except Exception:
            log.exception("failed to report post-generate finish error for %s", conv_id)
    finally:
        stages["finish"] = round(time.monotonic() - finish_started, 2)
        if run_started is not None:
            await asyncio.to_thread(
                generation_timing.add_stages,
                timing_id, stages, total_sec=time.monotonic() - run_started, outcome=outcome, calls=model_usage.current())
