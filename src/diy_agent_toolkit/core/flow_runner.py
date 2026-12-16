"""Wykonanie przepływu bez człowieka (F-51, F-53, F-55, F-57).

Kody wyjścia (``FlowRun.exit_code``):

- 0: sukces,
- 1: krok zakończył się błędem,
- 2: błąd w pliku przepływu, parametrach lub wyrażeniu,
- 3: problem z dostawcą modelu (klucz, sieć, proxy),
- 4: krok potrzebował zgody, której plik przepływu nie daje (``approve``),
- 130: przerwano (Ctrl+C).

Silnik nigdy nie pyta w terminalu. Każdy przebieg ma log w ``~/.diy/runs/`` (F-57).
Gdy przepływ działa jako narzędzie serwera MCP (F-64), brakującą zgodę albo odpowiedź
może dać człowiek po stronie klienta: silnik woła wtedy ``approver`` / ``asker``.
"""

from __future__ import annotations

import fnmatch
import importlib
import json
import re
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from diy_agent_toolkit.core import expr, runs
from diy_agent_toolkit.core.errors import ConfigError, DiyError
from diy_agent_toolkit.core.flows import (
    CTX_INPUTS,
    CTX_STEPS,
    ERROR_NAME,
    Flow,
    Retry,
    Step,
    load_python_module,
)
from diy_agent_toolkit.core.runner import ToolCall
from diy_agent_toolkit.core.security import SCRIPT_TOOL, SHELL_TOOL
from diy_agent_toolkit.i18n import tr

if TYPE_CHECKING:
    from diy_agent_toolkit.core.config import Profile, Settings
    from diy_agent_toolkit.core.registry import Registry

EXIT_OK = 0
ANSWER_FIELD = "odpowiedz"
EXIT_FAILED = 1
EXIT_CONFIG = 2
EXIT_PROVIDER = 3
EXIT_APPROVAL = 4
EXIT_CANCELLED = 130

# Narzędzia plikowe agenta, które w trybie tylko do odczytu i tak są zablokowane.
_WRITE_TOOLS = ("write_file", "edit_file")
MAX_PREVIEW = 120


class ApprovalRequired(DiyError):
    """Krok chciał zrobić coś, na co plik przepływu nie daje zgody (F-55)."""

    exit_code = EXIT_APPROVAL


class StepFailed(DiyError):
    """Krok zakończył się błędem (po wszystkich ponowieniach)."""

    def __init__(
        self, step_id: str, message: str, *, exit_code: int = EXIT_FAILED, hint: str | None = None
    ) -> None:
        super().__init__(
            tr("Krok {step_id}: {message}").format(step_id=step_id, message=message), hint=hint
        )
        self.step_id = step_id
        self.reason = message
        self.exit_code = exit_code


@dataclass(frozen=True)
class FlowEvent:
    """Zdarzenie przebiegu do pokazania na żywo (CLI) albo jako postęp MCP (etap 3c).

    Rodzaje: ``start``, ``step``, ``done``, ``skip``, ``fail``, ``retry``, ``tool_call``,
    ``continue``, ``end``.
    """

    kind: str
    step: str | None = None
    text: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)


EventCallback = Callable[[FlowEvent], None]
ModelFactory = Callable[["Profile"], Any]
# Zgoda człowieka na wywołania narzędzi w kroku (id kroku, wywołania) -> zatwierdzić?
Approver = Callable[[str, list[ToolCall]], bool]
# Pytanie do człowieka (treść, schemat JSON odpowiedzi) -> odpowiedź albo None (odmowa).
Asker = Callable[[str, dict[str, Any]], "dict[str, Any] | None"]


@dataclass
class FlowRun:
    """Wynik przebiegu: status, wynik końcowy, błąd i ścieżka do logu."""

    id: str
    flow: str
    status: str
    output: Any = None
    error: str | None = None
    hint: str | None = None
    exit_code: int = EXIT_OK
    log_dir: Path | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "id": self.id,
            "flow": self.flow,
            "status": self.status,
            "output": self.output,
            "error": self.error,
            "exit_code": self.exit_code,
            "log": str(self.log_dir / runs.RUN_FILE) if self.log_dir else None,
            "steps": self.data.get("steps", []),
        }


def _now() -> datetime:
    return datetime.now().astimezone()


def _preview(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_PREVIEW else text[: MAX_PREVIEW - 1] + "…"


def _approved(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


_FENCE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n?```\s*$", re.DOTALL)


def parse_json_output(text: Any) -> Any:
    """``format: json``: odpowiedź agenta (także w bloku ```json) zamieniona na dane."""
    if not isinstance(text, str):
        return text
    body = text.strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()
    try:
        return json.loads(body)
    except ValueError:
        start = min((i for i in (body.find("{"), body.find("[")) if i >= 0), default=-1)
        if start >= 0:
            try:
                return json.JSONDecoder().raw_decode(body[start:])[0]
            except ValueError:
                pass
    raise ValueError(tr("odpowiedź nie jest poprawnym JSON-em (format: json)"))


def _as_list(value: Any, step_id: str) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, dict):
        return [{"key": k, "value": v} for k, v in value.items()]
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                return parsed
        return [line.strip() for line in text.splitlines() if line.strip()]
    if value is None:
        return []
    raise StepFailed(
        step_id,
        tr("for_each wymaga listy, a dostał {name}.").format(name=type(value).__name__),
        exit_code=EXIT_CONFIG,
    )


class FlowEngine:
    """Wykonuje przepływy w jednym workspace z jednym rejestrem narzędzi."""

    def __init__(
        self,
        *,
        workspace: Path,
        settings: Settings,
        registry: Registry,
        model_factory: ModelFactory | None = None,
        on_event: EventCallback | None = None,
        profile: str | None = None,
        model: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        log: bool = True,
        approver: Approver | None = None,
        asker: Asker | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self.settings = settings
        self.registry = registry
        self._model_factory = model_factory
        self._on_event = on_event
        self.profile = profile
        self.model = model
        self._sleep = sleep
        self._log = log
        self.approver = approver
        self.asker = asker
        self._models: dict[tuple[str, str | None], Any] = {}
        self._modules: dict[str, Any] = {}
        # Stan bieżącego przebiegu.
        self._flow: Flow | None = None
        self._data: dict[str, Any] = {}
        self._dir: Path | None = None

    # --- zdarzenia i log ---

    def emit(self, kind: str, step: str | None = None, text: str = "", **data: Any) -> None:
        if self._on_event is not None:
            self._on_event(FlowEvent(kind=kind, step=step, text=text, data=data))

    def _save(self) -> None:
        if self._dir is not None:
            runs.write_run(self._dir, self._data)

    def _new_record(self, step: Step, **extra: Any) -> dict[str, Any]:
        record: dict[str, Any] = {
            "id": step.id,
            "type": step.kind,
            "target": step.target,
            "status": "running",
            "started": _now().isoformat(timespec="seconds"),
            **extra,
        }
        self._data.setdefault("steps", []).append(record)
        self._save()
        return record

    # --- przebieg ---

    def run(
        self, flow: Flow, inputs: Mapping[str, Any] | None = None, *, kind: str | None = None
    ) -> FlowRun:
        """Uruchamia przepływ. Błąd parametrów to ``ConfigError`` (przed zapisem logu);
        błędy kroków trafiają do ``FlowRun`` (status, kod wyjścia, log)."""
        values = flow.prepare_inputs(inputs or {})
        started = _now()
        clock = time.monotonic()
        self._flow = flow
        self._dir = runs.new_run_dir(flow.name, started) if self._log else None
        run_id = self._dir.name if self._dir else f"{started:%Y%m%d-%H%M%S}-{flow.name}"
        self._data = {
            "id": run_id,
            "flow": flow.name,
            "file": str(flow.path),
            "kind": kind or flow.kind,
            "workspace": str(self.workspace),
            "inputs": values,
            "status": "running",
            "started": started.isoformat(timespec="seconds"),
            "steps": [],
        }
        self._save()
        self.emit("start", text=flow.name, run_id=run_id, inputs=values)
        result = FlowRun(id=run_id, flow=flow.name, status="running", log_dir=self._dir)
        try:
            if flow.func is not None:
                result.output = self._run_python_flow(flow, values)
            else:
                result.output = self._run_yaml(flow, values)
            result.status = "ok"
        except ApprovalRequired as exc:
            result.status, result.error, result.hint = "approval", exc.message, exc.hint
            result.exit_code = EXIT_APPROVAL
        except DiyError as exc:
            result.status, result.error, result.hint = "error", exc.message, exc.hint
            result.exit_code = exc.exit_code
        except KeyboardInterrupt:
            result.status, result.error = "cancelled", "Przerwano (Ctrl+C)."
            result.exit_code = EXIT_CANCELLED
            self._finish(result, clock)
            raise
        except Exception as exc:
            result.status = "error"
            result.error = f"{type(exc).__name__}: {exc}"
            result.exit_code = EXIT_FAILED
        self._finish(result, clock)
        return result

    def _finish(self, result: FlowRun, clock: float) -> None:
        self._data.update(
            status=result.status,
            output=result.output,
            error=result.error,
            hint=result.hint,
            exit_code=result.exit_code,
            finished=_now().isoformat(timespec="seconds"),
            duration_s=round(time.monotonic() - clock, 3),
        )
        for record in self._data.get("steps", []):
            if record.get("status") == "running":
                record["status"] = result.status if result.status != "ok" else "error"
        self._save()
        result.data = self._data
        self.emit(
            "end",
            text=result.status,
            status=result.status,
            exit_code=result.exit_code,
            duration_s=self._data["duration_s"],
        )

    def run_tool(self, name: str, args: Mapping[str, Any]) -> FlowRun:
        """Jedno narzędzie z rejestru jako przebieg z logiem (serwer MCP, F-63).

        Zgodę na wywołanie dał już klient MCP (F-64), więc narzędzie jest zatwierdzone.
        """
        entry = self.registry.tool(name)
        call_args = dict(args)

        def body(ctx: FlowContext) -> Any:
            step = Step(
                id=ctx._id(entry.name),
                kind="tool",
                target=entry.name,
                with_=call_args,
                approve=(entry.name,),
            )
            return ctx._execute(step)

        flow = Flow(
            name=entry.name,
            path=Path(entry.source),
            description=entry.description,
            func=body,
            scope=entry.scope,
        )
        return self.run(flow, {}, kind="tool")

    # --- YAML ---

    def _context(self, values: Mapping[str, Any]) -> dict[str, Any]:
        steps: dict[str, Any] = {}
        ctx: dict[str, Any] = {}
        for name in CTX_INPUTS:
            ctx[name] = dict(values)
        for name in CTX_STEPS:
            ctx[name] = steps
        return ctx

    def _run_yaml(self, flow: Flow, values: Mapping[str, Any]) -> Any:
        ctx = self._context(values)
        steps: dict[str, Any] = ctx[CTX_STEPS[0]]
        last: Any = None
        for step in flow.steps:
            try:
                status, output, attempts = self._exec_step(step, ctx)
            except (StepFailed, ApprovalRequired, expr.ExprError) as exc:
                message = getattr(exc, "reason", None) or exc.message
                steps[step.id] = _result(None, "error", message, 0)
                error_ctx = {"step": step.id, "message": message, "type": type(exc).__name__}
                if step.on_error == "continue" and not isinstance(exc, ApprovalRequired):
                    self.emit("continue", step.id, message)
                    continue
                self._run_handlers(step.handlers, ctx, error_ctx, step.id)
                self._run_handlers(flow.handlers, ctx, error_ctx, None)
                if isinstance(exc, expr.ExprError):
                    raise StepFailed(
                        step.id, exc.message, exit_code=EXIT_CONFIG, hint=exc.hint
                    ) from exc
                raise
            steps[step.id] = _result(output, status, None, attempts)
            if status != "skipped":
                last = output
        if flow.output is not None:
            return expr.render(flow.output, ctx)
        return last

    def _run_handlers(
        self,
        handlers: Iterable[Step],
        ctx: dict[str, Any],
        error: dict[str, Any],
        parent: str | None,
    ) -> None:
        local = {**ctx, ERROR_NAME: error}
        for handler in handlers:
            try:
                status, output, attempts = self._exec_step(
                    handler, local, handler_for=parent or "flow"
                )
                ctx[CTX_STEPS[0]].setdefault(handler.id, _result(output, status, None, attempts))
            except DiyError as exc:
                # Błąd w obsłudze błędu nie przykrywa pierwotnego błędu.
                self.emit("fail", handler.id, exc.message)

    def _exec_step(
        self, step: Step, ctx: Mapping[str, Any], *, handler_for: str | None = None
    ) -> tuple[str, Any, int]:
        extra = {"handler_for": handler_for} if handler_for else {}
        record = self._new_record(step, **extra)
        clock = time.monotonic()
        self.emit("step", step.id, step.label(), step_type=step.kind, target=step.target)
        try:
            if step.for_each is not None:
                items = _as_list(expr.render(step.for_each, ctx), step.id)
                outputs = []
                attempts = 0
                record["items"] = len(items)
                for index, item in enumerate(items):
                    local = {**ctx, "item": item, "element": item, "index": index}
                    if step.when is not None and not expr.condition(step.when, local):
                        continue
                    output, used = self._attempts(step, local, record)
                    attempts += used
                    outputs.append(output)
                status, output = "ok", outputs
            elif step.when is not None and not expr.condition(step.when, ctx):
                status, output, attempts = "skipped", None, 0
            else:
                output, attempts = self._attempts(step, ctx, record)
                status = "ok"
        except (StepFailed, ApprovalRequired, expr.ExprError) as exc:
            record.update(
                status="approval" if isinstance(exc, ApprovalRequired) else "error",
                error=getattr(exc, "reason", None) or exc.message,
                duration_s=round(time.monotonic() - clock, 3),
            )
            self._save()
            self.emit("fail", step.id, record["error"])
            raise
        record.update(
            status=status,
            output=output,
            attempts=attempts,
            duration_s=round(time.monotonic() - clock, 3),
        )
        self._save()
        if status == "skipped":
            self.emit("skip", step.id, tr("warunek when niespełniony"))
        else:
            self.emit("done", step.id, _preview(output), duration_s=record["duration_s"])
        return status, output, attempts

    def _attempts(
        self, step: Step, ctx: Mapping[str, Any], record: dict[str, Any], *, raw: bool = False
    ) -> tuple[Any, int]:
        total = step.retry.retries + 1
        for attempt in range(1, total + 1):
            try:
                return self._call(step, ctx, record, raw=raw), attempt
            except (ApprovalRequired, expr.ExprError, KeyboardInterrupt):
                raise
            except Exception as exc:
                message = _describe(exc)
                exit_code = exc.exit_code if isinstance(exc, DiyError) else EXIT_FAILED
                hint = exc.hint if isinstance(exc, DiyError) else None
                record.setdefault("errors", []).append(message)
                if attempt >= total or exit_code == EXIT_CONFIG:
                    raise StepFailed(step.id, message, exit_code=exit_code, hint=hint) from exc
                delay = step.retry.delay * (2 ** (attempt - 1))
                self.emit("retry", step.id, message, attempt=attempt + 1, of=total, delay=delay)
                self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    def _call(
        self, step: Step, ctx: Mapping[str, Any], record: dict[str, Any], *, raw: bool = False
    ) -> Any:
        args = dict(step.with_) if raw else expr.render(dict(step.with_), ctx)
        if step.kind == "tool":
            record["input"] = args
            output = self._call_tool(step, args)
        elif step.kind == "python":
            record["input"] = args
            func = step.func if step.func is not None else self._python_func(step.target)
            output = func(**args)
        else:
            prompt = step.prompt or ""
            if not raw:
                prompt = expr.render(prompt, ctx)
                if not isinstance(prompt, str):
                    prompt = json.dumps(prompt, ensure_ascii=False, default=str)
            record["input"] = prompt
            output = self._run_agent(step, prompt, record)
        if step.format == "json":
            output = parse_json_output(output)
        return output

    # --- typy kroków ---

    def _approvals(self, step: Step) -> tuple[str, ...]:
        flow_approve = self._flow.approve if self._flow is not None else ()
        return (*flow_approve, *step.approve)

    def _call_tool(self, step: Step, args: dict[str, Any]) -> Any:
        entry = self.registry.tool(step.target)
        if entry.risky and not _approved(entry.name, self._approvals(step)):
            call = ToolCall(name=entry.name, args=dict(args))
            if self._ask_approval(step, [call]):
                return self._invoke(entry.name, args)
            raise ApprovalRequired(
                tr(
                    "Krok {id}: narzędzie {name} wymaga zgody, a przepływ jej nie "
                    "daje. Przebieg przerwany bez wykonania narzędzia."
                ).format(id=step.id, name=entry.name),
                hint=tr(
                    "Dodaj w pliku przepływu: approve: [{name}] (dla całego przepływu "
                    "albo tylko w tym kroku)."
                ).format(name=entry.name),
            )
        return self._invoke(entry.name, args)

    def _invoke(self, name: str, args: dict[str, Any]) -> Any:
        """Narzędzie bez modelu, z wpisem w dzienniku narzędzi (F-42)."""
        from diy_agent_toolkit.core.toollog import logged_call

        flow = self._flow.name if self._flow is not None else None
        return logged_call(
            lambda: self.registry.invoke(name, args),
            enabled=self.settings.security.tool_log,
            source="flow",
            tool=name,
            args=args,
            workspace=self.workspace,
            agent=flow,
        )

    def _ask_approval(self, step: Step, calls: list[ToolCall]) -> bool:
        """Pyta człowieka (przez klienta MCP) o zgodę; bez ``approver`` zawsze nie."""
        if self.approver is None:
            return False
        approved = bool(self.approver(step.id, calls))
        record = next(
            (r for r in reversed(self._data.get("steps", [])) if r.get("id") == step.id), None
        )
        if record is not None:
            key = "approved_by_user" if approved else "declined_by_user"
            record.setdefault(key, []).extend(c.name for c in calls)
            self._save()
        self.emit(
            "note",
            step.id,
            (tr("Zgoda użytkownika: ") if approved else tr("Brak zgody użytkownika: "))
            + ", ".join(c.preview() for c in calls),
        )
        return approved

    def _python_func(self, target: str) -> Callable[..., Any]:
        module_ref, _, func_name = target.rpartition(":")
        if module_ref.endswith(".py"):
            path = Path(module_ref)
            if not path.is_absolute():
                base = self._flow.base_dir if self._flow is not None else self.workspace
                path = base / path
            key = str(path.resolve())
            if key not in self._modules:
                if not path.is_file():
                    raise ConfigError(tr("Nie ma pliku {path} (krok python).").format(path=path))
                name = "diy_flow_steps." + re.sub(r"\W", "_", key)
                self._modules[key] = load_python_module(path, name)
            module = self._modules[key]
        else:
            folder = str(self._flow.base_dir) if self._flow is not None else ""
            added = bool(folder) and folder not in sys.path
            if added:
                sys.path.insert(0, folder)
            try:
                module = importlib.import_module(module_ref)
            except ImportError as exc:
                raise ConfigError(
                    tr("Nie da się zaimportować {module_ref!r}: {exc}.").format(
                        module_ref=module_ref, exc=exc
                    )
                ) from None
            finally:
                if added and folder in sys.path:
                    sys.path.remove(folder)
        func = getattr(module, func_name, None)
        if not callable(func):
            raise ConfigError(
                tr("W {module_ref} nie ma funkcji {func_name!r}.").format(
                    module_ref=module_ref, func_name=func_name
                )
            )
        return func  # type: ignore[no-any-return]

    def _chat_model(self, profile: Profile) -> Any:
        key = (profile.name, profile.model)
        if key not in self._models:
            if self._model_factory is not None:
                self._models[key] = self._model_factory(profile)
            else:
                from diy_agent_toolkit.core import providers

                self._models[key] = providers.build_chat_model(profile, self.settings.network)
        return self._models[key]

    def _run_agent(self, step: Step, prompt: str, record: dict[str, Any]) -> Any:
        from diy_agent_toolkit.core import providers
        from diy_agent_toolkit.core.builder import iter_levels, map_levels, pick_profile, resolve
        from diy_agent_toolkit.core.factory import AgentOptions, build_agent
        from diy_agent_toolkit.core.runner import run_task

        resolved = resolve(self.registry, step.target)
        if step.tools is not None:
            resolved = replace(resolved, tools=tuple(self.registry.select_tools(step.tools)))
        if step.skills is not None:
            resolved = replace(
                resolved,
                skills=tuple(self.registry.select_skills(step.skills)),
                skills_restricted=True,
            )
        flow = self._flow
        profile = pick_profile(
            self.settings,
            resolved.definition,
            step.profile or self.profile or (flow.profile if flow else None),
            step.model or self.model or (flow.model if flow else None),
        )
        options = resolved.options(
            self.workspace,
            settings=self.settings,
            model_factory=self._chat_model,
            read_only=step.read_only,
            approval=True,
            log_source="flow",
            pdf_mode=profile.pdf_mode(),
        )
        patterns = self._approvals(step)

        def apply_approvals(level: AgentOptions) -> AgentOptions:
            # Zgody przepływu działają na każdym poziomie podagentów (F-19, F-23).
            tools = level.approval_tools
            need = [t for t in tools if not _approved(t, patterns)]
            # Komendy powłoki (F-41): approve: [shell] daje zgodę na wszystkie, bez niej
            # działają tylko komendy z listy dozwolonych; przepływ nie przerywa się na nich.
            shell_mode = "allowlist" if SHELL_TOOL in need else "all"
            # Skrypty skilli (F-26) tak samo: approve: [run_skill_script] albo [skills] allow.
            script_mode = "allowlist" if SCRIPT_TOOL in need else "all"
            need = [t for t in need if t not in (SHELL_TOOL, "execute", SCRIPT_TOOL)]
            if level.read_only:
                need = [t for t in need if t not in _WRITE_TOOLS]
            granted = [t for t in tools if t not in need]
            if level.read_only:
                granted = [t for t in granted if t not in _WRITE_TOOLS]
            return replace(
                level,
                approval_tools=tuple(need),
                shell_mode=shell_mode,
                script_mode=script_mode,
                system_prompt=level.system_prompt + flow_prompt(granted),
            )

        options = map_levels(options, apply_approvals)
        need = any(level.approval_tools for level in iter_levels(options))
        checkpointer = None
        if need:
            from langgraph.checkpoint.memory import InMemorySaver

            checkpointer = InMemorySaver()
        record.update(agent=resolved.name, profile=profile.name, model=profile.model)
        calls: list[dict[str, Any]] = record.setdefault("tool_calls", [])

        def on_call(call: ToolCall) -> None:
            calls.append({"name": call.name, "args": call.args})
            self._save()
            self.emit("tool_call", step.id, call.preview(), name=call.name)

        try:
            agent = build_agent(self._chat_model(profile), options, checkpointer=checkpointer)
            result = run_task(
                agent,
                prompt,
                on_step=on_call,
                thread_id=uuid.uuid4().hex if checkpointer else None,
                approve=(lambda calls: self._ask_approval(step, calls))
                if self.approver is not None
                else None,
            )
        except DiyError:
            raise
        except Exception as exc:
            friendly = providers.describe_provider_error(exc, profile, self.settings.network)
            if friendly is not None:
                raise friendly from exc
            raise
        if result.usage:
            usage = record.setdefault("usage", {})
            for key, value in result.usage.items():
                usage[key] = usage.get(key, 0) + value
        if result.pending:
            names = sorted({c.name for c in result.pending})
            first = result.pending[0].preview()
            if self.approver is not None:
                raise ApprovalRequired(
                    tr(
                        "Krok {id}: użytkownik nie zgodził się na {first}. Przebieg "
                        "przerwany bez wykonania tej operacji."
                    ).format(id=step.id, first=first)
                )
            raise ApprovalRequired(
                tr(
                    "Krok {id}: agent chciał wykonać {first}, a przepływ nie daje "
                    "zgody na {x}. Przebieg przerwany bez wykonania tej operacji."
                ).format(id=step.id, first=first, x=", ".join(names)),
                hint=tr(
                    "Dodaj w pliku przepływu: approve: [{x}] albo ustaw read_only: "
                    "true, jeśli krok ma tylko czytać."
                ).format(x=", ".join(names)),
            )
        return result.output

    # --- przepływ w Pythonie (F-52) ---

    def _run_python_flow(self, flow: Flow, values: Mapping[str, Any]) -> Any:
        """Funkcja ``@flow`` uruchomiona jako graf LangGraph (API funkcyjne: entrypoint
        i task). Każde wywołanie ``ctx.tool``/``ctx.agent``/``ctx.step`` to zadanie grafu
        i krok w logu."""
        import inspect

        from langgraph.func import entrypoint

        assert flow.func is not None
        context = FlowContext(self, values)
        params = inspect.signature(flow.func).parameters
        func = flow.func

        @entrypoint()
        def graph(inputs: dict[str, Any]) -> Any:
            kwargs = dict(inputs)
            if "ctx" in params:
                kwargs["ctx"] = context
            return func(**kwargs)

        try:
            return graph.invoke(dict(values))
        except (DiyError, KeyboardInterrupt):
            raise
        except Exception as exc:
            raise StepFailed(context.current or flow.name, _describe(exc)) from exc


def flow_prompt(granted: Iterable[str]) -> str:
    """Dopisek do promptu agenta w kroku przepływu (F-55): nie ma człowieka do pytania.

    Bez niego agent (albo skill) prosi o potwierdzenie przed operacją, której zgoda jest
    już w pliku przepływu, i kończy krok pytaniem, na które nikt nie odpowie.
    """
    lines = [
        "",
        tr(
            "TRYB AUTOMATYCZNY: wykonujesz krok przepływu uruchomionego bez "
            "człowieka (np. z harmonogramu). Nikt nie odpowie na pytania ani "
            "nie potwierdzi operacji."
        ),
        tr(
            "- Nie pytaj o zgodę ani potwierdzenie i nie kończ odpowiedzi "
            "pytaniem. Wykonaj zadanie do końca, a w odpowiedzi opisz, co "
            "zrobiłeś."
        ),
        tr(
            "- Instrukcje (także w skillach), które każą poczekać na "
            "potwierdzenie użytkownika, uznaj za spełnione dla operacji, na "
            "które przepływ daje zgodę."
        ),
    ]
    granted = list(dict.fromkeys(granted))
    if granted:
        lines.append(
            tr("- Przepływ zatwierdził z góry narzędzia: ")
            + ", ".join(granted)
            + tr(". Używaj ich bez pytania, gdy zadanie tego wymaga.")
        )
    # Celowo nie podajemy listy narzędzi bez zgody: agent, który o niej wie, rezygnuje
    # z operacji i kończy krok „sukcesem”. Zgody pilnuje toolkit (kod 4 z podpowiedzią).
    lines.append(
        tr(
            "- Gdy zadanie wymaga narzędzia (np. zapisu pliku), po prostu je "
            "wywołaj. Nie oceniaj sam, czy masz na to zgodę, i nie rezygnuj z "
            "operacji z tego powodu: zgód pilnuje toolkit."
        )
    )
    lines.append(
        tr("- Gdy czegoś brakuje i nie da się dokończyć zadania, napisz krótko, czego brakuje.")
    )
    return "\n".join(lines) + "\n"


def _result(output: Any, status: str, error: str | None, attempts: int) -> dict[str, Any]:
    return {
        "output": output,
        "wynik": output,
        "status": status,
        "error": error,
        "attempts": attempts,
    }


def _describe(exc: BaseException) -> str:
    if isinstance(exc, StepFailed):
        return exc.reason
    if isinstance(exc, DiyError):
        return exc.message
    text = str(exc).strip()
    if hasattr(exc, "errors") and callable(exc.errors):  # pydantic ValidationError
        try:
            parts = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
            text = "; ".join(parts) or text
        except Exception:
            pass
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _run_as_task(func: Callable[[], Any]) -> Any:
    """Wywołanie wewnątrz ``@entrypoint`` jako zadanie LangGraph (``task``)."""
    from langgraph.func import task

    as_task: Any = task(name="krok")
    step: Any = as_task(func)

    try:
        return step().result()
    except RuntimeError as exc:
        # Poza grafem (np. ``ctx`` w teście jednostkowym) wywołujemy wprost.
        if "context" in str(exc).lower() or "runnable" in str(exc).lower():
            return func()
        raise


class FlowContext:
    """``ctx`` w przepływie ``@flow``: kroki zapisywane w logu przebiegu (F-52, F-57)."""

    def __init__(self, engine: FlowEngine, inputs: Mapping[str, Any]) -> None:
        self._engine = engine
        self.inputs = dict(inputs)
        self.workspace = engine.workspace
        self.current: str | None = None
        self._counts: dict[str, int] = {}

    def _id(self, base: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_-]", "_", base)
        count = self._counts.get(base, 0) + 1
        self._counts[base] = count
        return base if count == 1 else f"{base}-{count}"

    def _execute(self, step: Step) -> Any:
        engine = self._engine
        self.current = step.id

        def body() -> Any:
            record = engine._new_record(step)
            clock = time.monotonic()
            engine.emit("step", step.id, step.label(), step_type=step.kind, target=step.target)
            try:
                output, attempts = engine._attempts(step, {}, record, raw=True)
            except (StepFailed, ApprovalRequired) as exc:
                record.update(
                    status="approval" if isinstance(exc, ApprovalRequired) else "error",
                    error=getattr(exc, "reason", None) or exc.message,
                    duration_s=round(time.monotonic() - clock, 3),
                )
                engine._save()
                engine.emit("fail", step.id, record["error"])
                raise
            record.update(
                status="ok",
                output=output,
                attempts=attempts,
                duration_s=round(time.monotonic() - clock, 3),
            )
            engine._save()
            engine.emit("done", step.id, _preview(output), duration_s=record["duration_s"])
            return output

        return _run_as_task(body)

    def tool(
        self, name: str, /, *, retry: int = 0, approve: Iterable[str] = (), **args: Any
    ) -> Any:
        """Wywołuje narzędzie z rejestru bez modelu."""
        step = Step(
            id=self._id(name),
            kind="tool",
            target=name,
            with_=args,
            retry=Retry(retries=retry),
            approve=tuple(approve),
        )
        return self._execute(step)

    def agent(
        self,
        prompt: str,
        /,
        agent: str = "default",
        *,
        tools: Iterable[str] | None = None,
        skills: Iterable[str] | None = None,
        approve: Iterable[str] = (),
        read_only: bool = False,
        format: str = "text",
        retry: int = 0,
        profile: str | None = None,
        model: str | None = None,
    ) -> Any:
        """Zadanie dla agenta; zwraca odpowiedź (``format="json"`` = dane z JSON-a)."""
        step = Step(
            id=self._id(f"agent-{agent}"),
            kind="agent",
            target=agent,
            prompt=prompt,
            tools=tuple(tools) if tools is not None else None,
            skills=tuple(skills) if skills is not None else None,
            approve=tuple(approve),
            read_only=read_only,
            format=format,
            retry=Retry(retries=retry),
            profile=profile,
            model=model,
        )
        return self._execute(step)

    def step(self, name: str, func: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        """Dowolna funkcja jako nazwany krok w logu (np. zapis pliku, wysłanie maila)."""
        step = Step(
            id=self._id(name),
            kind="python",
            target=getattr(func, "__name__", name),
            func=lambda: func(*args, **kwargs),
        )
        return self._execute(step)

    def ask(
        self,
        question: str,
        /,
        *,
        default: str | None = None,
        choices: Iterable[str] | None = None,
    ) -> str:
        """Pyta człowieka w trakcie przepływu (MCP elicitation, F-64).

        Bez człowieka (``diy run``, cron) zwraca ``default``; bez wartości domyślnej przebieg
        kończy się kodem 4, jak przy braku zgody.
        """
        options = [str(c) for c in choices] if choices is not None else None
        engine = self._engine
        field_schema: dict[str, Any] = {"type": "string", "title": question}
        if options:
            field_schema["enum"] = options
        if default is not None:
            field_schema["default"] = default
        schema = {
            "type": "object",
            "properties": {ANSWER_FIELD: field_schema},
            "required": [ANSWER_FIELD],
        }
        where = self.current or "ask"
        answer: dict[str, Any] | None = None
        if engine.asker is not None:
            answer = engine.asker(question, schema)
        if answer is not None and ANSWER_FIELD in answer:
            value = str(answer[ANSWER_FIELD])
            engine._data.setdefault("answers", []).append({"question": question, "answer": value})
            engine._save()
            engine.emit(
                "note",
                self.current,
                tr("Odpowiedź: {question} → {value}").format(question=question, value=value),
            )
            return value
        if default is not None:
            engine.emit(
                "note",
                self.current,
                tr("{question} → {default} (domyślnie)").format(question=question, default=default),
            )
            return default
        if engine.asker is None:
            raise ApprovalRequired(
                tr("Krok {where}: przepływ pyta „{question}”, a nie ma kogo zapytać.").format(
                    where=where, question=question
                ),
                hint=tr(
                    "Podaj default= w ctx.ask() albo uruchom przepływ z klienta MCP, "
                    "który pozwala odpowiadać na pytania."
                ),
            )
        raise ApprovalRequired(
            tr("Krok {where}: użytkownik nie odpowiedział na „{question}”.").format(
                where=where, question=question
            )
        )

    def log(self, message: str) -> None:
        """Notatka w logu przebiegu i na stderr."""
        self._engine._data.setdefault("notes", []).append(str(message))
        self._engine._save()
        self._engine.emit("note", self.current, str(message))
