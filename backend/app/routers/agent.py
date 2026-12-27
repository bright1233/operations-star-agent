import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.actions import (
    ACTION_CREATE_TASK,
    ACTION_PAUSE_TASK,
    ACTION_RESUME_TASK,
    PLAN_VERSION,
    SUPPORTED_TASK_TYPES,
    compute_plan_hash,
    draft_confirmation_card,
)
from app.agent.graph import agent_graph
from app.agent.model import get_structured_model_client
from app.agent.runner import run_business_graph, run_mission_graph, run_task_planning_graph
from app.core.config import settings
from app.core.permissions import (
    accessible_account_ids,
    effective_permission_codes,
    ensure_account_access,
    ensure_resource_access,
)
from app.core.statuses import AgentRunStatus, ApprovalStatus, TaskStatus
from app.deps import current_user, db_session
from app.models import (
    AgentCheckpoint,
    AgentHandoffRecord,
    AgentMemory,
    AgentMessage,
    AgentRun,
    AgentThread,
    ApprovalRequest,
    AuditLog,
    Task,
    TaskTemplate,
    User,
)
from app.schemas import (
    AgentActionConfirmRequest,
    AgentActionConfirmResponse,
    AgentActionDraftPayload,
    AgentActionPreviewRequest,
    AgentAskRequest,
    AgentAskResponse,
    AgentCheckpointRead,
    AgentExecutionPlan,
    AgentHandoffRead,
    AgentMemoryRead,
    AgentMemoryReview,
    AgentMessageCreate,
    AgentPlanRequest,
    AgentPlanResponse,
    AgentRunAction,
    AgentRunRead,
    AgentThreadCreate,
    AgentThreadDetailRead,
    AgentThreadRead,
    AgentThreadUpdate,
)
from app.services.agent_checkpoint import (
    build_resume_payload,
    latest_graph_checkpoint,
    persist_graph_trace,
)
from app.services.agent_memory import (
    build_thread_summary,
    create_memory_candidates,
    extract_memory_candidates,
    load_account_memories,
    load_recent_messages,
    memory_to_dict,
    review_memory,
    update_thread_context,
)
from app.services.approval_policy import task_requires_approval
from app.services.browser_prepare import prepare_role_environment
from app.services.task_pause import pause_task as pause_task_service
from app.services.task_pause import resume_task as resume_task_service
from app.services.thread_title import generate_thread_title
from app.tools.registry import TOOL_REGISTRY

router = APIRouter(prefix="/agent", tags=["agent"])


def _sse_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


async def owned_thread(thread_id: str, session: AsyncSession, user: User) -> AgentThread:
    thread = await session.scalar(select(AgentThread).where(AgentThread.id == thread_id, AgentThread.user_id == user.id))
    if thread is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent thread not found")
    await ensure_account_access(session, user, thread.account_scope)
    return thread


async def owned_run(run_id: str, session: AsyncSession, user: User) -> AgentRun:
    run = await session.scalar(
        select(AgentRun)
        .join(AgentThread, AgentThread.id == AgentRun.thread_id)
        .where(AgentRun.id == run_id, AgentThread.user_id == user.id)
    )
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent run not found")
    thread = await session.get(AgentThread, run.thread_id)
    if thread is not None:
        await ensure_account_access(session, user, thread.account_scope)
    return run


@router.post("/threads", response_model=AgentThreadRead, status_code=status.HTTP_201_CREATED)
async def create_thread(
    payload: AgentThreadCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentThread:
    await ensure_account_access(session, user, payload.account_ids)
    title = payload.title.strip()
    is_default_title = title == "\u65b0\u4f1a\u8bdd"
    thread = AgentThread(
        user_id=user.id,
        title=title,
        title_source="default" if is_default_title else "manual",
        title_locked=not is_default_title,
        account_scope=payload.account_ids,
    )
    session.add(thread)
    await session.flush()
    session.add(AuditLog(actor_id=user.id, action="agent.thread.created", resource_type="agent_thread", resource_id=thread.id))
    await session.commit()
    await session.refresh(thread)
    return thread


@router.get("/threads", response_model=list[AgentThreadRead])
async def list_threads(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[AgentThread]:
    result = await session.scalars(
        select(AgentThread).where(AgentThread.user_id == user.id).order_by(AgentThread.updated_at.desc()).limit(100)
    )
    threads = list(result.all())
    for thread in threads:
        await ensure_account_access(session, user, thread.account_scope)
    return threads


@router.get("/threads/{thread_id}", response_model=AgentThreadDetailRead)
async def get_thread(
    thread_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> dict:
    thread = await owned_thread(thread_id, session, user)
    messages = list(
        (
            await session.scalars(
                select(AgentMessage)
                .where(AgentMessage.thread_id == thread.id)
                .order_by(AgentMessage.created_at.desc())
                .limit(100)
            )
        ).all()
    )
    runs = list(
        (
            await session.scalars(
                select(AgentRun)
                .where(AgentRun.thread_id == thread.id)
                .order_by(AgentRun.created_at.desc())
                .limit(50)
            )
        ).all()
    )
    return {
        "id": thread.id,
        "user_id": thread.user_id,
        "title": thread.title,
        "title_source": thread.title_source,
        "title_locked": thread.title_locked,
        "title_generated_at": thread.title_generated_at,
        "account_scope": thread.account_scope,
        "summary": thread.summary,
        "context_json": thread.context_json or {},
        "created_at": thread.created_at,
        "updated_at": thread.updated_at,
        "messages": list(reversed(messages)),
        "runs": list(reversed(runs)),
    }


@router.patch("/threads/{thread_id}", response_model=AgentThreadRead)
async def rename_thread(
    thread_id: str,
    payload: AgentThreadUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentThread:
    thread = await owned_thread(thread_id, session, user)
    thread.title = payload.title.strip()
    thread.title_source = "manual"
    thread.title_locked = True
    thread.title_generated_at = None
    session.add(AuditLog(actor_id=user.id, action="agent.thread.renamed", resource_type="agent_thread", resource_id=thread.id))
    await session.commit()
    await session.refresh(thread)
    return thread


@router.post("/threads/{thread_id}/context/clear", response_model=AgentThreadRead)
async def clear_thread_context(
    thread_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentThread:
    thread = await owned_thread(thread_id, session, user)
    thread.context_json = {}
    session.add(
        AuditLog(
            actor_id=user.id,
            action="agent.thread.context_cleared",
            resource_type="agent_thread",
            resource_id=thread.id,
        )
    )
    await session.commit()
    await session.refresh(thread)
    return thread


@router.get("/memories", response_model=list[AgentMemoryRead])
async def list_agent_memories(
    account_ids: list[str] | None = Query(default=None),
    memory_status: str | None = Query(default=None, alias="status"),
    include_inactive: bool = False,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[AgentMemory]:
    """List memories visible to the current user and account scope."""
    requested = sorted({str(item).strip() for item in (account_ids or []) if str(item).strip()})
    if requested:
        await ensure_account_access(session, user, requested)
    else:
        requested = sorted(await accessible_account_ids(session, user))
    if memory_status and memory_status not in {"candidate", "confirmed", "rejected", "superseded", "expired"}:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unsupported memory status")
    query = select(AgentMemory).where(AgentMemory.user_id == user.id)
    if requested:
        query = query.where(AgentMemory.account_id.is_(None) | AgentMemory.account_id.in_(requested))
    else:
        query = query.where(AgentMemory.account_id.is_(None))
    if memory_status:
        query = query.where(AgentMemory.status == memory_status)
    if not include_inactive:
        query = query.where(AgentMemory.active.is_(True))
    return list((await session.scalars(query.order_by(AgentMemory.updated_at.desc()).limit(200))).all())


@router.post("/memories/{memory_id}/review", response_model=AgentMemoryRead)
async def review_agent_memory(
    memory_id: str,
    payload: AgentMemoryReview,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentMemory:
    memory = await session.scalar(
        select(AgentMemory).where(AgentMemory.id == memory_id, AgentMemory.user_id == user.id)
    )
    if memory is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent memory not found")
    if memory.status not in {"candidate", "confirmed"}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent memory is no longer reviewable")
    if memory.account_id:
        await ensure_account_access(session, user, [memory.account_id])
    reviewed = await review_memory(
        session,
        memory_id=memory.id,
        user_id=user.id,
        approve=payload.approve,
        reviewer_id=user.id,
    )
    if reviewed is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent memory not found")
    session.add(
        AuditLog(
            actor_id=user.id,
            action="agent.memory.confirmed" if payload.approve else "agent.memory.rejected",
            resource_type="agent_memory",
            resource_id=memory.id,
            metadata_json={"memory_type": memory.memory_type, "account_id": memory.account_id},
        )
    )
    await session.commit()
    await session.refresh(reviewed)
    return reviewed


@router.delete("/memories/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent_memory(
    memory_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> None:
    memory = await session.scalar(
        select(AgentMemory).where(AgentMemory.id == memory_id, AgentMemory.user_id == user.id)
    )
    if memory is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent memory not found")
    if memory.account_id:
        await ensure_account_access(session, user, [memory.account_id])
    memory.active = False
    memory.status = "rejected"
    metadata = dict(memory.metadata_json or {})
    metadata.update({"deleted_by": user.id, "deleted_at": datetime.now(UTC).isoformat()})
    memory.metadata_json = metadata
    session.add(
        AuditLog(
            actor_id=user.id,
            action="agent.memory.deleted",
            resource_type="agent_memory",
            resource_id=memory.id,
            metadata_json={"memory_type": memory.memory_type, "account_id": memory.account_id},
        )
    )
    await session.commit()


@router.delete("/threads/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_thread(
    thread_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> None:
    thread = await owned_thread(thread_id, session, user)
    run_ids = select(AgentRun.id).where(AgentRun.thread_id == thread.id)
    await session.execute(delete(AgentCheckpoint).where(AgentCheckpoint.run_id.in_(run_ids)))
    await session.execute(delete(AgentRun).where(AgentRun.thread_id == thread.id))
    await session.execute(delete(AgentMessage).where(AgentMessage.thread_id == thread.id))
    session.add(AuditLog(actor_id=user.id, action="agent.thread.deleted", resource_type="agent_thread", resource_id=thread.id))
    await session.delete(thread)
    await session.commit()


@router.post("/threads/{thread_id}/messages", response_model=AgentRunRead, status_code=status.HTTP_201_CREATED)
async def create_message(
    thread_id: str,
    payload: AgentMessageCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentRun:
    thread = await owned_thread(thread_id, session, user)
    session.add(AgentMessage(thread_id=thread.id, role="user", content=payload.content))
    await session.flush()
    try:
        state = await agent_graph.ainvoke(
            {
                "thread_id": thread.id,
                "conversation_id": thread.id,
                "user_id": user.id,
                "account_ids": thread.account_scope,
                "user_input": payload.content,
            }
        )
        plan = state.get("plan", {})
        run_status = AgentRunStatus.PENDING_APPROVAL if state.get("approval_required") else AgentRunStatus.COMPLETED
        final_response = state.get("final_response", "")
        errors = state.get("errors", [])
    except (RuntimeError, ValueError) as exc:
        state = {}
        plan = {}
        run_status = AgentRunStatus.FAILED
        final_response = "智能体计划生成失败，请稍后重试。"
        errors = [{"code": "AGENT_RUN_FAILED", "message": str(exc)[:500]}]
    model = get_structured_model_client().model or "rules"
    run = AgentRun(
        thread_id=thread.id,
        prompt_version="v1",
        graph_version="legacy-agent-graph-v1",
        model=model,
        plan={**plan, "errors": errors} if errors else plan,
        status=run_status,
        usage={},
    )
    session.add(run)
    await session.flush()
    session.add(
        AgentCheckpoint(
            run_id=run.id,
            node="validate_plan",
            state_ref={"intent": state.get("intent", "unknown"), "errors": errors, "plan": plan},
        )
    )
    session.add(
        AgentMessage(
            thread_id=thread.id,
            role="assistant",
            content=final_response,
            metadata_json={"run_id": run.id, "status": run_status},
        )
    )
    thread.summary = build_thread_summary(
        thread,
        {"answer": final_response, "task_filter": {"type": plan.get("task_type", "")}},
        str(state.get("intent", "unknown")),
    )
    session.add(
        AuditLog(
            actor_id=user.id,
            action="agent.run.created",
            resource_type="agent_run",
            resource_id=run.id,
            metadata_json={"thread_id": thread.id, "status": run_status, "model": model},
        )
    )
    await session.commit()
    await session.refresh(run)
    return run


@router.post("/runs/{run_id}/confirm", response_model=AgentRunRead)
async def confirm_run(
    run_id: str,
    payload: AgentRunAction,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentRun:
    run = await owned_run(run_id, session, user)
    if run.status != AgentRunStatus.PENDING_APPROVAL:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent run is not awaiting confirmation")
    plan = AgentExecutionPlan.model_validate(run.plan)
    if not plan.tools:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent run has no executable tools")
    await ensure_account_access(session, user, plan.target_accounts)
    permission_codes = await effective_permission_codes(session, user.id)
    unknown = [name for name in plan.tools if name not in TOOL_REGISTRY]
    if unknown:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Unregistered agent tools: {', '.join(unknown)}")
    task_ids: list[str] = []
    effective_dry_run = bool(plan.dry_run or settings.global_dry_run)
    if not settings.agent_actions_enabled and not effective_dry_run:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent action execution is disabled; use the Action Graph rollout switch before enabling live writes.",
        )
    for tool_name in plan.tools:
        definition = TOOL_REGISTRY[tool_name]
        task = Task(
            type=tool_name,
            status=TaskStatus.PENDING if effective_dry_run else TaskStatus.PENDING_APPROVAL,
            created_by=user.id,
            target_accounts=list(plan.target_accounts),
            params={
                **plan.parameters,
                "agent_run_id": run.id,
                "agent_thread_id": run.thread_id,
                "plan_intent": plan.intent,
            },
            dry_run=effective_dry_run,
            idempotency_key=f"agent-run:{run.id}:{tool_name}",
            permission_snapshot={"codes": list(permission_codes)},
            permission_version=1,
        )
        session.add(task)
        await session.flush()
        task_ids.append(task.id)
        if task.status == TaskStatus.PENDING_APPROVAL and definition.risk_level in {"write_low", "write_high", "account"}:
            session.add(ApprovalRequest(task_id=task.id, status=ApprovalStatus.PENDING))
    run.status = AgentRunStatus.CONFIRMED
    run.usage = {**run.usage, "confirmation_note": payload.note}
    run.task_ids = task_ids
    session.add(AgentCheckpoint(run_id=run.id, node="approval_confirmed", state_ref={"note": payload.note, "task_ids": task_ids}))
    session.add(
        AuditLog(
            actor_id=user.id,
            action="agent.run.confirmed",
            resource_type="agent_run",
            resource_id=run.id,
            metadata_json={"task_ids": task_ids},
        )
    )
    await session.commit()
    await session.refresh(run)
    return run


@router.post("/runs/{run_id}/resume", response_model=AgentRunRead)
async def resume_run(
    run_id: str,
    payload: AgentRunAction,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentRun:
    run = await owned_run(run_id, session, user)
    if run.status not in {AgentRunStatus.PENDING_APPROVAL, AgentRunStatus.CONFIRMED, AgentRunStatus.RESUMED}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent run cannot be resumed")

    # Resuming an agent run must reconnect its persisted tasks to the normal
    # Beat/Worker path. We only make already-created, dispatchable tasks due;
    # approval-gated tasks remain untouched until a reviewer approves them.
    now = datetime.now(UTC)
    scheduled: list[str] = []
    deferred: list[str] = []
    awaiting_approval: list[str] = []
    terminal: list[str] = []
    latest_checkpoint = await latest_graph_checkpoint(session, run_id=run.id)
    # A pending-approval run has no executable tasks yet. Only confirmed (or
    # previously resumed) runs may reconnect persisted task IDs to scheduling.
    if run.task_ids and run.status in {AgentRunStatus.CONFIRMED, AgentRunStatus.RESUMED}:
        tasks = list(
            (
                await session.scalars(
                    select(Task).where(Task.id.in_(run.task_ids), Task.created_by == user.id)
                )
            ).all()
        )
        found_ids = {task.id for task in tasks}
        terminal.extend(task_id for task_id in run.task_ids if task_id not in found_ids)
        for task in tasks:
            if task.status == TaskStatus.PENDING_APPROVAL:
                awaiting_approval.append(task.id)
                continue
            if task.status not in {TaskStatus.PENDING, TaskStatus.APPROVED}:
                terminal.append(task.id)
                continue
            due_at = task.scheduled_at
            if due_at is not None and due_at.tzinfo is None:
                due_at = due_at.replace(tzinfo=UTC)
            if due_at is not None and due_at > now:
                deferred.append(task.id)
                continue
            if task.scheduled_at is None:
                task.scheduled_at = now
            scheduled.append(task.id)

    run.status = AgentRunStatus.RESUMED
    resume_state = {
        "scheduled_task_ids": scheduled,
        "deferred_task_ids": deferred,
        "awaiting_approval_task_ids": awaiting_approval,
        "terminal_or_missing_task_ids": terminal,
        "last_checkpoint": {
            "node": latest_checkpoint.node,
            "state_ref": latest_checkpoint.state_ref,
        }
        if latest_checkpoint is not None
        else None,
    }
    run.usage = {**run.usage, "resume_note": payload.note, "resume": resume_state}
    session.add(
        AgentCheckpoint(
            run_id=run.id,
            node="resumed",
            state_ref={"note": payload.note, **resume_state},
        )
    )
    session.add(
        AuditLog(
            actor_id=user.id,
            action="agent.run.resumed",
            resource_type="agent_run",
            resource_id=run.id,
            metadata_json=resume_state,
        )
    )
    await session.commit()
    await session.refresh(run)
    return run


@router.get("/runs/{run_id}/events", response_model=list[AgentCheckpointRead])
async def run_events(
    run_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[AgentCheckpoint]:
    run = await owned_run(run_id, session, user)
    result = await session.scalars(
        select(AgentCheckpoint).where(AgentCheckpoint.run_id == run.id).order_by(AgentCheckpoint.created_at)
    )
    return list(result.all())


@router.get("/runs/{run_id}/handoffs", response_model=list[AgentHandoffRead])
async def run_handoffs(
    run_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[AgentHandoffRecord]:
    run = await owned_run(run_id, session, user)
    result = await session.scalars(
        select(AgentHandoffRecord)
        .where(AgentHandoffRecord.run_id == run.id)
        .order_by(AgentHandoffRecord.created_at)
    )
    return list(result.all())


@router.post("/plan", response_model=AgentPlanResponse)
async def create_plan(
    payload: AgentPlanRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentPlanResponse:
    await ensure_account_access(session, user, payload.account_ids)
    state = await agent_graph.ainvoke(
        {
            "conversation_id": "stateless-plan",
            "user_id": user.id,
            "account_ids": payload.account_ids,
            "user_input": payload.user_input,
        }
    )
    return AgentPlanResponse(
        intent=state.get("intent", "unknown"),
        selected_tools=state.get("selected_tools", []),
        risk_level=state.get("risk_level", "read"),
        approval_required=state.get("approval_required", False),
        plan=AgentExecutionPlan.model_validate(state.get("plan", {})),
        final_response=state.get("final_response", ""),
    )


async def _execute_readonly_agent(
    payload: AgentAskRequest,
    session: AsyncSession,
    user: User,
    stream_queue=None,
    supervisor_result: dict | None = None,
) -> AgentAskResponse:
    """Answer an operational question without exposing write-capable tools."""
    if payload.thread_id:
        thread = await owned_thread(payload.thread_id, session, user)
        account_scope = payload.account_ids or thread.account_scope
    else:
        account_scope = payload.account_ids
        await ensure_account_access(session, user, account_scope)
        thread = AgentThread(user_id=user.id, title="\u65b0\u4f1a\u8bdd", account_scope=account_scope)
        session.add(thread)
        await session.flush()
        session.add(
            AuditLog(
                actor_id=user.id,
                action="agent.thread.created",
                resource_type="agent_thread",
                resource_id=thread.id,
                metadata_json={"source": "agent.ask"},
            )
        )
    conversation_context = dict(thread.context_json or {})
    recent_messages = await load_recent_messages(session, thread.id)
    account_memories = await load_account_memories(
        session,
        user.id,
        account_scope,
        managed_role_id=str((conversation_context.get("role") or {}).get("managed_role_id") or "") or None,
        query=payload.message,
    )
    has_user_message = await session.scalar(
        select(AgentMessage.id)
        .where(AgentMessage.thread_id == thread.id, AgentMessage.role == "user")
        .limit(1)
    )
    should_generate_title = not thread.title_locked and has_user_message is None
    await ensure_account_access(session, user, account_scope)
    session.add(AgentMessage(thread_id=thread.id, role="user", content=payload.message))
    try:
        state = await run_business_graph(
            str((supervisor_result or {}).get("flow") or "insight"),
            {
                "thread_id": thread.id,
                "user_id": user.id,
                "user": user,
                "session": session,
                "account_ids": account_scope,
                "user_input": payload.message,
                "start_date": payload.start_date,
                "end_date": payload.end_date,
                "mode": payload.mode,
                "stream_queue": stream_queue,
                "conversation_context": conversation_context,
                "recent_messages": recent_messages,
                "account_memories": account_memories,
                "selected_agents": list((supervisor_result or {}).get("selected_agents", [])),
                "capabilities": list((supervisor_result or {}).get("capabilities", [])),
                "capability_tools": list((supervisor_result or {}).get("capability_tools", [])),
                "communication_mode": str((supervisor_result or {}).get("communication_mode", "shared_state") or "shared_state"),
                "legacy_handoff_trace": bool((supervisor_result or {}).get("legacy_handoff_trace", False)),
                "flow": str((supervisor_result or {}).get("flow", "") or ""),
                "current_phase": str((supervisor_result or {}).get("current_phase", "") or ""),
                "shared_state_version": str((supervisor_result or {}).get("shared_state_version", "") or ""),
                "route_trace": list((supervisor_result or {}).get("route_trace", [])),
                "supervisor_decision": dict((supervisor_result or {}).get("supervisor_decision", {})),
                "route_confidence": float((supervisor_result or {}).get("route_confidence", 1.0) or 1.0),
                "clarification_question": str((supervisor_result or {}).get("clarification_question", "") or ""),
                "graph_version": str((supervisor_result or {}).get("graph_version", "") or ""),
            },
        )
        result = state.get("result", {})
    except (RuntimeError, ValueError, KeyError) as exc:
        state = {"intent": "unknown", "specialist": "Supervisor Agent"}
        result = {
            "answer": "智能体查询失败，请稍后重试。",
            "warnings": [str(exc)[:200]],
        }
    intent = state.get("intent", "unknown")
    specialist = state.get("specialist", "Supervisor Agent")
    answer = str(result.get("answer", ""))
    memory_candidates: list[dict[str, Any]] = []
    if intent != "write":
        candidates = extract_memory_candidates(
            payload.message,
            account_ids=account_scope,
            managed_role_id=str((conversation_context.get("role") or {}).get("managed_role_id") or "") or None,
            source_ref=f"agent_thread:{thread.id}",
        )
        created_candidates = await create_memory_candidates(
            session,
            user_id=user.id,
            candidates=candidates,
        )
        memory_candidates = [memory_to_dict(item) for item in created_candidates]
        if memory_candidates and stream_queue is not None:
            await stream_queue.put({"event": "memory_candidates", "data": {"items": memory_candidates}})
    resolved_mode = {
        "chat": "chat",
        "status": "task_environment",
        "data": "data_content_analysis",
        "analysis": "data_content_analysis",
        "content": "data_content_analysis",
        "data_content": "data_content_analysis",
        "advice": "operations_advice",
    }.get(intent, "chat")
    result = {**result, "resolved_mode": resolved_mode, "memory_candidates": memory_candidates}
    conversation_context = update_thread_context(thread, result, intent)
    response_specialist = {
        "status": "Task Status Agent",
        "data": "Data Analysis Agent",
        "analysis": "Data Analysis Agent",
        "content": "Content Agent",
        "data_content": "Data Analysis Agent",
    }.get(intent, specialist)
    title_update = None
    if should_generate_title:
        generated_title = await generate_thread_title(payload.message)
        thread.title = generated_title.title
        thread.title_source = generated_title.source
        thread.title_generated_at = datetime.now(UTC)
        title_update = {
            "thread_id": thread.id,
            "title": thread.title,
            "title_source": thread.title_source,
            "title_generated_at": thread.title_generated_at,
        }
    run = AgentRun(
        thread_id=thread.id,
        prompt_version="readonly-v1",
        graph_version="readonly-graph-v2",
        model=str(result.get("model_analysis", {}).get("model") or settings.llm_model or "rules"),
        plan={
            "intent": intent,
            "specialist": specialist,
            "mode": payload.mode,
            "resolved_mode": resolved_mode,
            "flow": state.get("flow", "insight"),
            "capabilities": state.get("capabilities", []),
            "capability_tools": state.get("capability_tools", []),
            "communication_mode": state.get("communication_mode", "shared_state"),
            "model_analysis": result.get("model_analysis", {}),
            "supervisor_decision": state.get("supervisor_decision", {}),
        },
        status=AgentRunStatus.COMPLETED,
        usage={
            "mode": payload.mode,
            "resolved_mode": resolved_mode,
            "graph_version": "readonly-graph-v2",
            "account_scope": account_scope,
            "model_analysis": result.get("model_analysis", {}),
            "selected_agents": state.get("selected_agents", []),
            "capabilities": state.get("capabilities", []),
            "capability_tools": state.get("capability_tools", []),
            "route_trace": state.get("route_trace", []),
        },
    )
    session.add(run)
    await session.flush()
    result = {
        **result,
        "run_id": run.id,
        "graph_version": run.graph_version,
        "flow": state.get("flow", "insight"),
        "capabilities": state.get("capabilities", []),
        "capability_tools": state.get("capability_tools", []),
        "communication_mode": state.get("communication_mode", "shared_state"),
        "route_confidence": float(state.get("route_confidence", 1.0) or 1.0),
    }
    session.add(
        AgentCheckpoint(
            run_id=run.id,
            node="supervisor",
            state_ref={
                "intent": intent,
                "specialist": specialist,
                "account_scope": account_scope,
                "selected_agents": state.get("selected_agents", []),
                "capabilities": state.get("capabilities", []),
                "communication_mode": state.get("communication_mode", "shared_state"),
                "route_trace": state.get("route_trace", []),
                "resume_payload": build_resume_payload(
                    {
                        **state,
                        "run_id": run.id,
                        "thread_id": thread.id,
                        "intent": intent,
                        "flow": state.get("flow", "insight"),
                        "current_phase": "completed",
                    }
                ),
            },
        )
    )
    for handoff in result.get("handoffs", []):
        if not isinstance(handoff, dict):
            continue
        session.add(
            AgentHandoffRecord(
                run_id=run.id,
                from_agent=str(handoff.get("from_agent") or "unknown")[:80],
                to_agent=str(handoff.get("to_agent") or "unknown")[:80],
                handoff_type=str(handoff.get("handoff_type") or "evidence_bundle")[:80],
                payload_json=dict(handoff.get("payload") or {}),
                confidence=float(handoff.get("confidence", 1.0) or 1.0),
                source_run_id=str(handoff.get("source_run_id") or "")[:36],
            )
        )
    session.add(
        AgentCheckpoint(
            run_id=run.id,
            node=specialist.lower().replace(" ", "_"),
            state_ref={"sources": result.get("sources", []), "warnings": result.get("warnings", [])},
        )
    )
    await persist_graph_trace(
        session,
        run_id=run.id,
        trace=state.get("route_trace", []),
        base_state={"intent": intent, "account_scope": account_scope},
    )
    session.add(
        AgentMessage(
            thread_id=thread.id,
            role="assistant",
            content=answer,
            metadata_json={
                "run_id": run.id,
                "intent": intent,
                "specialist": specialist,
                "result": result,
                "selected_agents": state.get("selected_agents", []),
                "route_trace": state.get("route_trace", []),
            },
        )
    )
    thread.summary = build_thread_summary(thread, result, intent)
    session.add(
        AuditLog(
            actor_id=user.id,
            action="agent.ask.completed",
            resource_type="agent_run",
            resource_id=run.id,
            metadata_json={
                "thread_id": thread.id,
                "intent": intent,
                "specialist": specialist,
                "mode": payload.mode,
                "resolved_mode": resolved_mode,
                "model_analysis": result.get("model_analysis", {}),
                "memory_candidates": memory_candidates,
            },
        )
    )
    await session.commit()
    await session.refresh(run)
    if stream_queue is not None and title_update is not None:
        await stream_queue.put({"event": "title", "data": title_update})
    return AgentAskResponse(
        thread_id=thread.id,
        thread_title=thread.title,
        run_id=run.id,
        intent=intent,
        mode=payload.mode,
        resolved_mode=resolved_mode,
        specialist=response_specialist,
        answer=answer,
        presentation=result.get("presentation", {}),
        cards=result.get("cards", []),
        table=result.get("table", []),
        chart=result.get("chart", {}),
        coverage=result.get("coverage", {}),
        task_scope=result.get("task_scope", {}),
        task_filter=result.get("task_filter", {}),
        role_filter=result.get("role_filter", {}),
        error_groups=result.get("error_groups", []),
        sources=result.get("sources", []),
        warnings=result.get("warnings", []),
        links=result.get("links", []),
        model_analysis=result.get("model_analysis", {}),
        context_json=conversation_context,
        selected_agents=state.get("selected_agents", []),
        route_trace=state.get("route_trace", []),
        supervisor_decision=state.get("supervisor_decision", {}),
        route_confidence=float(state.get("route_confidence", 1.0) or 1.0),
        clarification_question=str(state.get("clarification_question", "") or ""),
        graph_version=run.graph_version,
        memory_candidates=memory_candidates,
    )


@router.post("/ask", response_model=AgentAskResponse, status_code=status.HTTP_201_CREATED)
async def ask_readonly_agent(
    payload: AgentAskRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentAskResponse:
    return await _execute_readonly_agent(payload, session, user)


@router.post("/ask/stream")
async def stream_readonly_agent(
    payload: AgentAskRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> StreamingResponse:
    """Stream progress, answer deltas, and the persisted result over SSE."""

    async def generate():
        stream_queue = asyncio.Queue()
        task = asyncio.create_task(_execute_readonly_agent(payload, session, user, stream_queue))
        yield _sse_event("status", {"stage": "routing", "message": "正在选择智能体"})
        meta_sent = False
        streamed_chars = 0
        try:
            while not task.done():
                try:
                    event = await asyncio.wait_for(stream_queue.get(), timeout=2)
                    event_name = str(event.get("event", ""))
                    if event_name == "meta":
                        meta_sent = True
                        yield _sse_event("meta", event.get("data", {}))
                    elif event_name == "delta":
                        content = str(event.get("content", ""))
                        streamed_chars += len(content)
                        yield _sse_event("delta", {"content": content})
                    elif event_name == "title":
                        yield _sse_event("title", event.get("data", {}))
                except TimeoutError:
                    yield _sse_event("ping", {"message": "智能体正在处理"})
            response = task.result()
            while not stream_queue.empty():
                event = stream_queue.get_nowait()
                event_name = str(event.get("event", ""))
                if event_name == "meta":
                    meta_sent = True
                    yield _sse_event("meta", event.get("data", {}))
                elif event_name == "delta":
                    content = str(event.get("content", ""))
                    streamed_chars += len(content)
                    yield _sse_event("delta", {"content": content})
                elif event_name == "title":
                    yield _sse_event("title", event.get("data", {}))
            serialized = response.model_dump(mode="json")
            if not meta_sent:
                yield _sse_event(
                    "meta",
                    {
                        "thread_id": response.thread_id,
                        "thread_title": response.thread_title,
                        "run_id": response.run_id,
                        "specialist": response.specialist,
                        "resolved_mode": response.resolved_mode,
                    },
                )
            if streamed_chars == 0:
                yield _sse_event("delta", {"content": response.answer})
            yield _sse_event("result", serialized)
            yield _sse_event(
                "done",
                {"thread_id": response.thread_id, "thread_title": response.thread_title, "run_id": response.run_id},
            )
        except asyncio.CancelledError:
            task.cancel()
            raise
        except (RuntimeError, ValueError, KeyError, TypeError):
            if not task.done():
                task.cancel()
            yield _sse_event("error", {"message": "智能体响应失败，请稍后重试"})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/auto/stream")
async def stream_auto_agent(
    payload: AgentAskRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> StreamingResponse:
    """Automatically route read-only questions and task actions through the Supervisor."""

    async def generate():
        try:
            await ensure_account_access(session, user, payload.account_ids)
            mission_state = await run_mission_graph(
                {
                    "user_input": payload.message,
                    "mode": "auto",
                    "user_id": user.id,
                    "account_ids": payload.account_ids,
                    "route_trace": [],
                }
            )
            supervisor_state = mission_state
            decision = supervisor_state.get("supervisor_decision", {})
            yield _sse_event("route", decision)

            if supervisor_state.get("route") == "action":
                if not settings.agent_actions_enabled:
                    yield _sse_event(
                        "error",
                        {
                            "code": "AGENT_ACTIONS_DISABLED",
                            "message": "自然语言任务创建尚未在此环境启用，请联系管理员完成灰度配置。",
                        },
                    )
                    return
                stream_queue: asyncio.Queue = asyncio.Queue()
                action_payload = AgentActionPreviewRequest(
                    message=payload.message,
                    thread_id=payload.thread_id,
                    account_ids=payload.account_ids,
                    prepare_environment=True,
                )
                task = asyncio.create_task(
                    _execute_action_preview(action_payload, session, user, stream_queue)
                )
                while not task.done():
                    try:
                        event = await asyncio.wait_for(stream_queue.get(), timeout=2)
                        yield _sse_event(str(event.get("event", "status")), event.get("data", {}))
                    except TimeoutError:
                        yield _sse_event("ping", {"message": "正在生成任务草案并检查浏览器环境"})
                draft = task.result()
                while not stream_queue.empty():
                    event = stream_queue.get_nowait()
                    yield _sse_event(str(event.get("event", "status")), event.get("data", {}))
                yield _sse_event(
                    "done",
                    {"thread_id": draft.thread_id, "run_id": draft.run_id, "route": "action"},
                )
                return

            stream_queue = asyncio.Queue()
            task = asyncio.create_task(
                _execute_readonly_agent(
                    payload,
                    session,
                    user,
                    stream_queue,
                    supervisor_result=supervisor_state,
                )
            )
            meta_sent = False
            streamed_chars = 0
            while not task.done():
                try:
                    event = await asyncio.wait_for(stream_queue.get(), timeout=2)
                    event_name = str(event.get("event", ""))
                    if event_name == "meta":
                        meta_sent = True
                    elif event_name == "delta":
                        streamed_chars += len(str(event.get("content", "")))
                    yield _sse_event(event_name, event.get("data", event))
                except TimeoutError:
                    yield _sse_event("ping", {"message": "专项智能体正在协作处理"})
            response = task.result()
            while not stream_queue.empty():
                event = stream_queue.get_nowait()
                event_name = str(event.get("event", ""))
                if event_name == "meta":
                    meta_sent = True
                elif event_name == "delta":
                    streamed_chars += len(str(event.get("content", "")))
                yield _sse_event(event_name, event.get("data", event))
            if not meta_sent:
                yield _sse_event(
                    "meta",
                    {
                        "thread_id": response.thread_id,
                        "thread_title": response.thread_title,
                        "run_id": response.run_id,
                        "specialist": response.specialist,
                        "resolved_mode": response.resolved_mode,
                    },
                )
            if streamed_chars == 0:
                yield _sse_event("delta", {"content": response.answer})
            yield _sse_event("result", response.model_dump(mode="json"))
            yield _sse_event(
                "done",
                {"thread_id": response.thread_id, "thread_title": response.thread_title, "run_id": response.run_id},
            )
        except asyncio.CancelledError:
            if "task" in locals() and not task.done():
                task.cancel()
            raise
        except HTTPException as exc:
            yield _sse_event("error", {"code": "AUTO_ROUTE_FAILED", "message": str(exc.detail)})
        except (RuntimeError, ValueError, KeyError, TypeError) as exc:
            if "task" in locals() and not task.done():
                task.cancel()
            yield _sse_event(
                "error",
                {"code": "AUTO_ROUTE_FAILED", "message": str(exc)[:300] or "自动路由失败，请稍后重试"},
            )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _require_agent_actions() -> None:
    """The Action Agent ships dark and is enabled per environment on rollout."""
    if not settings.agent_actions_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Agent actions are disabled on this environment")


async def _emit(queue, event: str, data: dict) -> None:
    if queue is not None:
        await queue.put({"event": event, "data": data})


async def _execute_action_preview(
    payload: AgentActionPreviewRequest,
    session: AsyncSession,
    user: User,
    stream_queue=None,
) -> AgentActionDraftPayload:
    """Turn natural language into an auditable task draft; never execute."""
    if payload.thread_id:
        thread = await owned_thread(payload.thread_id, session, user)
    else:
        thread = AgentThread(user_id=user.id, title="任务规划", account_scope=payload.account_ids)
        session.add(thread)
        await session.flush()
        session.add(
            AuditLog(
                actor_id=user.id,
                action="agent.thread.created",
                resource_type="agent_thread",
                resource_id=thread.id,
                metadata_json={"source": "agent.action.preview"},
            )
        )
    session.add(AgentMessage(thread_id=thread.id, role="user", content=payload.message))
    await session.flush()

    graph_state = await run_task_planning_graph(
        {
            "payload": payload,
            "session": session,
            "user": user,
            "stream_queue": stream_queue,
            "prepare_environment_fn": prepare_role_environment,
        }
    )
    draft = graph_state["draft"]
    resolution = graph_state["resolution"]
    plan = graph_state["plan"]
    environment: dict = graph_state.get("environment", {})
    is_task_control = draft.action in {ACTION_PAUSE_TASK, ACTION_RESUME_TASK}
    error_code = str(graph_state.get("error_code") or "")
    message = str(graph_state.get("message") or "")
    await _emit(stream_queue, "status", {"stage": "plan", "message": "正在生成任务方案"})
    card = draft_confirmation_card(plan, resolution)

    model_name = get_structured_model_client().model or "rules"
    run = AgentRun(
        thread_id=thread.id,
        prompt_version="action-v3",
        graph_version="action-graph-v1",
        model=model_name,
        plan=plan.model_dump(),
        status=AgentRunStatus.PLANNED,
        usage={
            "action": plan.action,
            "draft_parser": draft.parser,
            "environment": environment,
            "graph_version": "action-graph-v1",
            "graph_trace": graph_state.get("trace", []),
        },
    )
    session.add(run)
    await session.flush()
    await persist_graph_trace(
        session,
        run_id=run.id,
        trace=graph_state.get("trace", []),
        base_state={
            "action": plan.action,
            "missing_fields": plan.missing_fields,
            "error_code": error_code,
            "resume_payload": build_resume_payload(
                {
                    **graph_state,
                    "run_id": run.id,
                    "thread_id": thread.id,
                    "action": plan.action,
                    "task_type": plan.task_type,
                    "role_id": plan.role_id,
                    "account_id": plan.account_id,
                    "schedule_type": plan.schedule_type,
                    "schedule_config": plan.schedule_config,
                    "plan_hash": plan.plan_hash,
                    "plan_version": plan.plan_version,
                    "current_phase": "awaiting_confirmation",
                }
            ),
        },
    )
    assistant_text = message or (
        "已生成任务草案，请确认卡片内容后创建正式任务。"
        if plan.action == ACTION_CREATE_TASK and not plan.missing_fields
        else f"已生成{ '暂停' if plan.action == ACTION_PAUSE_TASK else '恢复' }任务方案，请确认任务编号和操作后继续。"
        if is_task_control and not plan.missing_fields
        else f"已解析意图：{plan.action}。请补充信息后重试。"
    )
    payload_out = AgentActionDraftPayload(
        run_id=run.id,
        thread_id=thread.id,
        graph_version=run.graph_version,
        action=plan.action,
        task_type=plan.task_type,
        role_id=plan.role_id,
        role_name=plan.role_name,
        account_id=plan.account_id,
        profile_id=plan.profile_id,
        schedule_type=plan.schedule_type,
        schedule_config=plan.schedule_config,
        timezone=plan.timezone,
        params=plan.parameters,
        missing_fields=plan.missing_fields,
        environment=environment,
        card=card,
        plan=plan,
        error_code=error_code,
        message=message,
        graph_trace=graph_state.get("trace", []),
    )
    session.add(
        AgentMessage(
            thread_id=thread.id,
            role="assistant",
            content=assistant_text,
            metadata_json={
                "run_id": run.id,
                "action": plan.action,
                "draft": True,
                "card": card,
                "error_code": error_code,
                "action_draft": payload_out.model_dump(mode="json"),
            },
        )
    )
    thread.context_json = {
        **(thread.context_json or {}),
        "last_action": plan.action,
        "task_type": {"type": plan.task_type, "label": plan.task_type},
        "updated_at": datetime.now(UTC).isoformat(),
    }
    thread.summary = build_thread_summary(
        thread,
        {"answer": assistant_text, "task_filter": {"type": plan.task_type}},
        "task_planning",
    )
    session.add(
        AuditLog(
            actor_id=user.id,
            action="agent.action.draft_created",
            resource_type="agent_run",
            resource_id=run.id,
            metadata_json={"thread_id": thread.id, "action": plan.action, "error_code": error_code},
        )
    )
    await session.commit()
    await session.refresh(run)

    await _emit(stream_queue, "draft", payload_out.model_dump(mode="json"))
    return payload_out


@router.post("/actions/preview", response_model=AgentActionDraftPayload, status_code=status.HTTP_201_CREATED)
async def preview_action(
    payload: AgentActionPreviewRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentActionDraftPayload:
    _require_agent_actions()
    await ensure_account_access(session, user, payload.account_ids)
    return await _execute_action_preview(payload, session, user)


@router.post("/actions/preview/stream")
async def stream_action_preview(
    payload: AgentActionPreviewRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> StreamingResponse:
    _require_agent_actions()
    await ensure_account_access(session, user, payload.account_ids)

    async def generate():
        stream_queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(_execute_action_preview(payload, session, user, stream_queue))
        try:
            while not task.done():
                try:
                    event = await asyncio.wait_for(stream_queue.get(), timeout=2)
                    yield _sse_event(str(event.get("event", "status")), event.get("data", {}))
                except TimeoutError:
                    yield _sse_event("ping", {"message": "正在处理任务方案"})
            result = task.result()
            while not stream_queue.empty():
                event = stream_queue.get_nowait()
                yield _sse_event(str(event.get("event", "status")), event.get("data", {}))
            yield _sse_event("done", {"run_id": result.run_id, "thread_id": result.thread_id})
        except asyncio.CancelledError:
            task.cancel()
            raise
        except HTTPException as exc:
            yield _sse_event("error", {"code": "ACTION_PREVIEW_FAILED", "message": str(exc.detail)})
        except (RuntimeError, ValueError, KeyError, TypeError):
            if not task.done():
                task.cancel()
            yield _sse_event("error", {"code": "ACTION_PREVIEW_FAILED", "message": "任务方案生成失败，请稍后重试"})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


async def _update_action_message_state(
    session: AsyncSession,
    run: AgentRun,
    *,
    action_status: str,
    result_message: str,
) -> None:
    messages = await session.scalars(
        select(AgentMessage)
        .where(AgentMessage.thread_id == run.thread_id, AgentMessage.role == "assistant")
        .order_by(AgentMessage.created_at.desc())
        .limit(30)
    )
    for message in messages:
        metadata = dict(message.metadata_json or {})
        if metadata.get("run_id") != run.id:
            continue
        metadata["action_state"] = {"status": action_status, "resultMessage": result_message}
        message.metadata_json = metadata
        return


@router.post("/actions/{run_id}/confirm", response_model=AgentActionConfirmResponse)
async def confirm_action(
    run_id: str,
    payload: AgentActionConfirmRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentActionConfirmResponse:
    """Create the real Task or TaskTemplate after the user confirms the card.

    Idempotent by run: the plan hash must match what the user saw, and the
    stored plan must still hash to its own ``plan_hash``.
    """
    _require_agent_actions()
    run = await owned_run(run_id, session, user)
    if run.status != AgentRunStatus.PLANNED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent action draft is not awaiting confirmation")
    created_at = run.created_at
    if created_at is not None:
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        expires_at = created_at + timedelta(minutes=max(1, settings.agent_action_draft_ttl_minutes))
        if datetime.now(UTC) > expires_at:
            run.status = AgentRunStatus.REJECTED
            session.add(
                AuditLog(
                    actor_id=user.id,
                    action="agent.action.expired",
                    resource_type="agent_run",
                    resource_id=run.id,
                    metadata_json={"expires_at": expires_at.isoformat()},
                )
            )
            await _update_action_message_state(
                session,
                run,
                action_status="expired",
                result_message="任务方案已过期，请重新生成后确认。",
            )
            await session.commit()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="任务方案已过期，请重新生成后确认")
    try:
        plan = AgentExecutionPlan.model_validate(run.plan)
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Stored action plan is invalid") from exc
    if plan.plan_version != PLAN_VERSION:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Unsupported action plan version")
    stored_hash = compute_plan_hash(plan)
    if stored_hash != plan.plan_hash or payload.plan_hash != plan.plan_hash:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="任务方案已变更，请重新生成后再确认")
    if plan.missing_fields:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"方案缺少必要信息：{'、'.join(plan.missing_fields)}")
    effective_dry_run = bool(payload.dry_run) if payload.dry_run is not None else bool(plan.dry_run or settings.global_dry_run)

    if plan.action == ACTION_CREATE_TASK:
        if plan.task_type not in SUPPORTED_TASK_TYPES or plan.task_type not in TOOL_REGISTRY:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="不支持的任务类型")
        await ensure_account_access(session, user, [plan.account_id] if plan.account_id else [])
        task_id = ""
        template_id = ""
        scheduled_at: datetime | None = None
        next_run_at: datetime | None = None
        if plan.schedule_type in {"daily", "weekly", "interval"}:
            config = dict(plan.schedule_config)
            if plan.schedule_type == "interval":
                config.setdefault("interval_minutes", 60)
            name = f"{plan.role_name or '角色'}·{plan.task_type}·{plan.schedule_type}"
            template = TaskTemplate(
                name=name[:160],
                type=plan.task_type,
                created_by=user.id,
                target_accounts=[plan.account_id] if plan.account_id else [],
                params={**plan.parameters, "agent_run_id": run.id, "role_name": plan.role_name},
                dry_run=effective_dry_run,
                schedule_type=plan.schedule_type,
                schedule_config=config,
                next_run_at=_parse_utc(plan.parameters.get("next_run_utc")),
                enabled=True,
                managed_role_id=plan.role_id or None,
                schedule_timezone=plan.timezone,
            )
            session.add(template)
            await session.flush()
            template_id = template.id
            next_run_at = template.next_run_at
        else:
            permission_codes = await effective_permission_codes(session, user.id)
            task = Task(
                type=plan.task_type,
                created_by=user.id,
                target_accounts=[plan.account_id] if plan.account_id else [],
                params={**plan.parameters, "agent_run_id": run.id, "role_name": plan.role_name},
                dry_run=effective_dry_run,
                scheduled_at=_parse_utc(plan.parameters.get("next_run_utc")),
                idempotency_key=f"agent-action:{run.id}",
                managed_role_id=plan.role_id or None,
                schedule_timezone=plan.timezone,
                preflight_snapshot=dict(plan.environment_check or {}),
                permission_snapshot={"codes": list(permission_codes)},
                permission_version=1,
            )
            task.status = (
                TaskStatus.PENDING_APPROVAL
                if task_requires_approval(task.type, dry_run=task.dry_run)
                else TaskStatus.PENDING
            )
            session.add(task)
            await session.flush()
            if task.status == TaskStatus.PENDING_APPROVAL:
                session.add(ApprovalRequest(task_id=task.id))
            task_id = task.id
            scheduled_at = task.scheduled_at
        run.status = AgentRunStatus.CONFIRMED
        run.task_ids = [task_id] if task_id else []
        run.usage = {**run.usage, "confirmation_note": payload.note, "template_id": template_id}
        session.add(
            AgentCheckpoint(
                run_id=run.id,
                node="action_confirmed",
                state_ref={"task_id": task_id, "template_id": template_id, "dry_run": effective_dry_run},
            )
        )
        session.add(
            AuditLog(
                actor_id=user.id,
                action="agent.action.confirmed",
                resource_type="agent_run",
                resource_id=run.id,
                metadata_json={"task_id": task_id, "template_id": template_id, "dry_run": effective_dry_run},
            )
        )
        if task_id:
            confirmation_message = "任务已创建，等待审批" if task_requires_approval(plan.task_type, dry_run=effective_dry_run) else "任务已创建"
            if scheduled_at:
                confirmation_message += f"，将于 {scheduled_at.isoformat()} 执行"
        else:
            confirmation_message = "周期任务已创建" + (f"，下次执行 {next_run_at.isoformat()}" if next_run_at else "")
        await _update_action_message_state(
            session,
            run,
            action_status="confirmed",
            result_message=confirmation_message,
        )
        await session.commit()
        return AgentActionConfirmResponse(
            run_id=run.id,
            created="task" if task_id else "task_template",
            task_id=task_id,
            template_id=template_id,
            status="pending_approval" if task_id else "scheduled",
            scheduled_at=scheduled_at,
            next_run_at=next_run_at,
            message=confirmation_message,
        )

    if plan.action in {ACTION_PAUSE_TASK, ACTION_RESUME_TASK}:
        reference = str(plan.parameters.get("task_reference") or "").strip()
        if not reference:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="请提供要暂停或恢复的任务编号")
        task = await session.get(Task, reference)
        if task is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
        await ensure_resource_access(session, user, task.target_accounts, task.created_by)
        if plan.action == ACTION_PAUSE_TASK:
            task = await pause_task_service(session, task, user, reason=payload.note)
            new_status = task.status
        else:
            task = await resume_task_service(session, task, user)
            new_status = task.status
        run.status = AgentRunStatus.CONFIRMED
        run.task_ids = [task.id]
        session.add(
            AuditLog(
                actor_id=user.id,
                action=f"agent.action.{plan.action}",
                resource_type="task",
                resource_id=task.id,
                metadata_json={"note": payload.note},
            )
        )
        action_message = f"任务已{'暂停' if plan.action == ACTION_PAUSE_TASK else '恢复'}"
        await _update_action_message_state(
            session,
            run,
            action_status="confirmed",
            result_message=action_message,
        )
        await session.commit()
        return AgentActionConfirmResponse(
            run_id=run.id, created="task", task_id=task.id, status=new_status, message=action_message
        )

    raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="该意图无需确认创建")


@router.post("/actions/{run_id}/reject", response_model=AgentRunRead)
async def reject_action(
    run_id: str,
    payload: AgentRunAction,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AgentRun:
    _require_agent_actions()
    run = await owned_run(run_id, session, user)
    if run.status != AgentRunStatus.PLANNED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent action draft is not awaiting rejection")
    run.status = AgentRunStatus.REJECTED
    run.usage = {**run.usage, "rejection_note": payload.note}
    session.add(AgentCheckpoint(run_id=run.id, node="action_rejected", state_ref={"note": payload.note}))
    session.add(
        AuditLog(actor_id=user.id, action="agent.action.rejected", resource_type="agent_run", resource_id=run.id, metadata_json={"note": payload.note})
    )
    await _update_action_message_state(
        session,
        run,
        action_status="rejected",
        result_message="已取消，未创建任何任务",
    )
    await session.commit()
    await session.refresh(run)
    return run


def _parse_utc(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
