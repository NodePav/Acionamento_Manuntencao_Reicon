from __future__ import annotations

import base64
import binascii
import json
import os
import re
import shutil
import threading
import csv
import io
import time
import textwrap
import tempfile
import copy
import hashlib
import unicodedata
from datetime import datetime
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from kpi_engine import calculate_kpis, canonical_machine_name, classify_opening_shift, order_timeline
from auth import (
    PERMISSIONS,
    ROLE_PERMISSIONS,
    has_permission,
    hash_pin,
    normalize_profile_name,
    normalize_role,
    permissions_for,
    validate_pin,
    validate_worker_code,
    verify_pin,
)


APP_ROOT = Path(__file__).resolve().parent
DATA_ROOT = Path(os.environ.get("OS_DATA_DIR", APP_ROOT))
WEB_ROOT = APP_ROOT / "web"
CONFIG_PATH = APP_ROOT / "Configuracoes" / "regras_2027.json"
PORT = int(os.environ.get("OS_APP_PORT", "8765"))
MAX_REQUEST_BODY_BYTES = 40 * 1024 * 1024
MAX_ORDER_IMAGES = 5
MAX_ORDER_IMAGE_BYTES = 5 * 1024 * 1024
MAX_ORDER_IMAGE_PIXELS = 40_000_000
WRITE_LOCK = threading.RLock()
BOOTSTRAP_TOKEN = secrets.token_urlsafe(24)
BOOTSTRAP_TOKEN_USED = False
ACTIVE_SESSIONS: dict[str, dict] = {}
SESSION_DURATION_SECONDS = 8 * 60 * 60
FAILED_PIN_ATTEMPTS: dict[str, list[float]] = {}
PIN_LOCKOUT_WINDOW_SECONDS = 300
PIN_MAX_ATTEMPTS = 5


class ReportGenerationError(RuntimeError):
    pass


def _database_path(root: Path, folder: str, year_month: str, filename_prefix: str) -> Path:
    year, month = year_month.split("-")
    return root / folder / year / month / f"{filename_prefix}_{year_month}.json"


def _read_database(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, list):
        raise ValueError(f"Banco mensal inválido: {path}")
    return data


def _prepare_order_images(images: object, stage: str) -> list[tuple[str, bytes]]:
    if images is None:
        return []
    if not isinstance(images, list):
        raise ValueError("As imagens devem ser enviadas em uma lista.")
    if len(images) > MAX_ORDER_IMAGES:
        raise ValueError(f"Anexe no máximo {MAX_ORDER_IMAGES} imagens por etapa.")

    from PIL import Image, ImageOps

    prepared = []
    for index, item in enumerate(images, start=1):
        if not isinstance(item, dict):
            raise ValueError("O formato de uma das imagens é inválido.")
        data_url = str(item.get("data_url", ""))
        match = re.fullmatch(r"data:image/(jpeg|png);base64,([A-Za-z0-9+/]+={0,2})", data_url)
        if match is None:
            raise ValueError("Anexe somente imagens JPEG ou PNG válidas.")
        try:
            raw_data = base64.b64decode(match.group(2), validate=True)
        except (binascii.Error, ValueError) as error:
            raise ValueError("Uma das imagens está corrompida.") from error
        if not raw_data or len(raw_data) > MAX_ORDER_IMAGE_BYTES:
            raise ValueError("Cada imagem deve ter no máximo 5 MB.")

        name = str(item.get("nome") or f"imagem_{index}").replace("\\", "/").rsplit("/", 1)[-1].strip()
        name = name[:120] or f"imagem_{index}"
        try:
            with Image.open(io.BytesIO(raw_data)) as image:
                expected_format = "JPEG" if match.group(1) == "jpeg" else "PNG"
                if image.format != expected_format:
                    raise ValueError(f"A imagem {name} não corresponde ao formato informado.")
                if image.width < 1 or image.height < 1 or image.width * image.height > MAX_ORDER_IMAGE_PIXELS:
                    raise ValueError(f"A imagem {name} tem dimensões muito grandes.")
                image.load()
                image = ImageOps.exif_transpose(image)
                if "A" in image.getbands() or "transparency" in image.info:
                    rgba = image.convert("RGBA")
                    normalized = Image.new("RGB", rgba.size, "white")
                    normalized.paste(rgba, mask=rgba.getchannel("A"))
                else:
                    normalized = image.convert("RGB")
                normalized.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                normalized.save(output, format="JPEG", quality=82, optimize=True)
        except ValueError:
            raise
        except (OSError, Image.DecompressionBombError) as error:
            raise ValueError(f"A imagem {name} não pôde ser lida.") from error
        prepared.append((name, output.getvalue()))
    return prepared


def _remove_files(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def _save_order_images(
    images: list[tuple[str, bytes]],
    order_number: int,
    opening_date: str,
    stage: str,
) -> tuple[list[dict], list[Path]]:
    if not images:
        return [], []
    year, month = opening_date[:4], opening_date[5:7]
    directory = DATA_ROOT / "Registros OS" / year / month / "Imagens"
    saved_files = []
    metadata = []
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for index, (name, image_data) in enumerate(images, start=1):
            path = directory / f"OS_{order_number:02d}_{stage}_{index:02d}.jpg"
            with path.open("xb") as file:
                saved_files.append(path)
                file.write(image_data)
            metadata.append({
                "nome": name,
                "arquivo": path.relative_to(DATA_ROOT).as_posix(),
            })
    except OSError:
        _remove_files(saved_files)
        raise
    return metadata, saved_files


def _resolve_data_file(relative_path: object) -> Path:
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise ValueError("O caminho do arquivo anexado é inválido.")
    root = DATA_ROOT.resolve()
    path = (root / relative_path).resolve()
    try:
        path.relative_to(root)
    except ValueError as error:
        raise ValueError("O caminho do arquivo anexado é inválido.") from error
    return path


def _report_date(date: object, hour: object = "") -> str:
    value = str(date or "")
    try:
        formatted = datetime.strptime(value, "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        formatted = value or "Não informado"
    return f"{formatted}  {hour or ''}".strip()


def _report_duration(total_minutes: int | None) -> str:
    if total_minutes is None:
        return "Não calculado"
    days, remainder = divmod(int(total_minutes), 1440)
    hours, minutes = divmod(remainder, 60)
    return " ".join(part for part in (f"{days} d" if days else "", f"{hours} h" if days or hours else "", f"{minutes} min") if part)


def _report_wrapped(value: object, width: int) -> list[str]:
    text = str(value or "Não informado")
    return [
        line
        for paragraph in text.splitlines() or [text]
        for line in (textwrap.wrap(paragraph, width=width, break_long_words=True, break_on_hyphens=False) or [""])
    ]


def _order_report_pages(record: dict) -> list[list[tuple]]:
    pages: list[list[tuple]] = [[]]
    y = 0.845

    def add(kind: str, data: object, height: float) -> None:
        nonlocal y
        if y - height < 0.085:
            pages.append([])
            y = 0.845
        pages[-1].append((kind, data, y, height))
        y -= height

    def section(title: str) -> None:
        nonlocal y
        if y - 0.095 < 0.085:
            pages.append([])
            y = 0.845
        add("section", title, 0.040)

    def pair(left: tuple[str, object], right: tuple[str, object]) -> None:
        left_lines = _report_wrapped(left[1], 24)
        right_lines = _report_wrapped(right[1], 24)
        while left_lines or right_lines:
            left_chunk, left_lines = left_lines[:35], left_lines[35:]
            right_chunk, right_lines = right_lines[:35], right_lines[35:]
            height = 0.036 + 0.016 * max(len(left_chunk), len(right_chunk))
            add("pair", (left[0], left_chunk, right[0], right_chunk), height)

    def paragraph(label: str, value: object) -> None:
        nonlocal y
        lines = _report_wrapped(value, 55)
        while lines:
            available = int((y - 0.085 - 0.029) / 0.016)
            if available < 1:
                pages.append([])
                y = 0.845
                available = int((y - 0.085 - 0.029) / 0.016)
            chunk, lines = lines[:available], lines[available:]
            add("paragraph", (label, chunk), 0.029 + len(chunk) * 0.016)
            if lines:
                label = f"{label} (continuação)"

    events = record.get("eventos") or []
    closing_event = next((event for event in reversed(events) if event.get("tipo") == "baixa"), {})
    section("01  IDENTIFICAÇÃO DA ORDEM DE SERVIÇO")
    status_label = {
        "aberta": "Aguardando atendimento",
        "aguardando_retomada": "Aguardando retomada",
        "em_andamento": "Em execução",
        "fechada": "Encerrada",
    }.get(record.get("status"), record.get("status"))
    pair(("Ordem de serviço", record.get("id")), ("Situação", status_label))
    pair(("Máquina / equipamento", record.get("maquina")), ("Componente / conjunto", record.get("componente")))
    pair(("Área de manutenção", record.get("natureza_manutencao")), ("Tipo de manutenção", record.get("tipo_manutencao")))
    pair(("Prioridade", record.get("prioridade")), ("Máquina parada", record.get("parada")))
    section("02  RESPONSÁVEIS E CRONOLOGIA")
    pair(("Solicitante", record.get("solicitante")), ("Abertura registrada por", record.get("aberta_por")))
    pair(("Abertura", _report_date(record.get("data_abertura"), record.get("hora_abertura"))),
         ("Encerramento", _report_date(record.get("data_fechamento"), record.get("hora_fechamento"))))
    maintainers = ", ".join(record.get("manutentores") or []) or "Não informado"
    pair(("Executores / manutentores", maintainers), ("Responsável pela baixa", closing_event.get("manutentor") or closing_event.get("usuario")))
    pair(("Turno de abertura", f"{record['turno_abertura']}º turno" if record.get("turno_abertura") else None),
         ("Ação preventiva necessária", record.get("acao_preventiva")))
    section("03  TEMPOS DA ORDEM DE SERVIÇO")
    times = _order_times(record)
    pair(("Espera até o 1º atendimento", _report_duration(times["espera_inicial_min"])),
         ("Espera entre turnos", _report_duration(times["espera_entre_turnos_min"])))
    pair(("Tempo de atuação efetiva", _report_duration(times["atuacao_min"])),
         ("Tempo total (abertura até baixa)", _report_duration(times["total_min"])))
    section("04  SOLICITAÇÃO E DIAGNÓSTICO")
    paragraph("Problema / sintomas informados", record.get("sintomas"))
    paragraph("Observações da abertura", record.get("observacao_abertura"))
    section("05  EXECUÇÃO E CONCLUSÃO")
    paragraph("Serviço executado", record.get("atuacao"))
    paragraph("Atuação informada na baixa", closing_event.get("atuacao"))
    paragraph("Observações de encerramento", record.get("observacao_fechamento"))
    section("06  SESSÕES DE ATENDIMENTO")
    sessions = record.get("atendimentos") or []
    if not sessions:
        paragraph("Atendimentos", "Não há sessões registradas.")
    for session in sessions:
        pair(("Responsável", session.get("manutentor")), ("Situação", str(session.get("status") or "").replace("_", " ")))
        pair(("Início", _report_date(session.get("data_inicio"), session.get("hora_inicio"))),
             ("Término", _report_date(session.get("data_fim"), session.get("hora_fim"))))
        if session.get("proximo_turno"):
            paragraph("Próximo turno", session["proximo_turno"])
        for label, key in (("Observação inicial", "observacao_inicio"), ("Passagem de turno", "observacao_passagem"),
                           ("Atuação registrada", "atuacao"), ("Observação de baixa", "observacao_fechamento")):
            if session.get(key):
                paragraph(label, session[key])
    section("07  HISTÓRICO DE AÇÕES")
    if not events:
        paragraph("Histórico", "Não há ações registradas.")
    for event in events:
        when = str(event.get("em") or "Não informado").replace("T", " ")
        actor = event.get("manutentor") or event.get("usuario") or "Não informado"
        paragraph("Registro", f"{when}  |  {str(event.get('tipo') or '').replace('_', ' ')}  |  {actor}")
        for label, key in (("Atuação", "atuacao"), ("Observação", "observacao")):
            if event.get(key):
                paragraph(label, event[key])
        if event.get("proximo_turno"):
            paragraph("Próximo turno", event["proximo_turno"])
    for heading, key in (("PROBLEMA INFORMADO", "imagens_abertura"), ("SERVIÇO EXECUTADO", "imagens_fechamento")):
        attachments = record.get(key) or []
        for index, attachment in enumerate(attachments, start=1):
            pages.append([("image", (heading, index, len(attachments), attachment), 0.845, 0.0)])
    return pages


def _create_order_report_pdf(record: dict, report_path: Path) -> None:
    try:
        from matplotlib.backends.backend_pdf import PdfPages
        from matplotlib.figure import Figure
        from matplotlib.patches import Rectangle
        from PIL import Image
    except ImportError as error:
        raise ReportGenerationError(
            "As bibliotecas Matplotlib e Pillow são necessárias para gerar o relatório PDF."
        ) from error

    temporary_path = report_path.with_name(f".{report_path.name}.{os.getpid()}.tmp")
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(WEB_ROOT / "assets" / "reicon-logo-header.png") as source:
            logo = source.convert("RGBA")
            bounds = logo.getchannel("A").getbbox()
            if bounds:
                logo = logo.crop(bounds)
        pages = _order_report_pages(record)
        with PdfPages(temporary_path) as pdf:
            metadata = pdf.infodict()
            metadata["Title"] = f"Relatório {record.get('id', 'OS')}"
            metadata["Author"] = "Reicon Condutores Elétricos"
            for page_index, content in enumerate(pages, start=1):
                figure = Figure(figsize=(8.27, 11.69), facecolor="white")
                figure.patches.extend([
                    Rectangle((0, 0.885), 1, 0.115, transform=figure.transFigure, facecolor="#141414", edgecolor="none"),
                    Rectangle((0, 0.878), 1, 0.007, transform=figure.transFigure, facecolor="#bada55", edgecolor="none"),
                    Rectangle((0.055, 0.057), 0.89, 0.001, transform=figure.transFigure, facecolor="#dce2dc", edgecolor="none"),
                ])
                logo_axes = figure.add_axes([0.055, 0.906, 0.23, 0.064], zorder=2)
                logo_axes.imshow(logo)
                logo_axes.axis("off")
                figure.text(0.34, 0.958, "REICON  |  MANUTENÇÃO", fontsize=9, color="#bada55", fontweight="bold")
                figure.text(0.34, 0.932, "RELATÓRIO DE ORDEM DE SERVIÇO", fontsize=12, color="white", fontweight="bold")
                figure.text(0.34, 0.910, str(record.get("id") or "OS"), fontsize=10, color="#dce2dc")
                figure.text(0.055, 0.035, "REICON CONDUTORES ELÉTRICOS  |  REGISTRO DE MANUTENÇÃO", fontsize=7, color="#6d7871")
                figure.text(0.945, 0.035, f"Página {page_index} de {len(pages)}", fontsize=8, color="#48564d", ha="right")
                for kind, data, y, height in content:
                    if kind == "section":
                        figure.patches.append(Rectangle((0.055, y - 0.027), 0.89, 0.027, transform=figure.transFigure, facecolor="#e7f2eb", edgecolor="none"))
                        figure.text(0.066, y - 0.019, data, fontsize=9, color="#167a4a", fontweight="bold")
                    elif kind == "pair":
                        left_label, left_lines, right_label, right_lines = data
                        figure.patches.append(Rectangle((0.055, y - height + 0.004), 0.89, height - 0.006, transform=figure.transFigure, facecolor="#f5f7f4", edgecolor="none"))
                        for x, label, lines in ((0.066, left_label, left_lines), (0.51, right_label, right_lines)):
                            figure.text(x, y - 0.015, label.upper(), fontsize=7, color="#6d7871", fontweight="bold")
                            for line_index, line in enumerate(lines):
                                figure.text(x, y - 0.032 - line_index * 0.016, line, fontsize=9, color="#1c2922")
                    elif kind == "paragraph":
                        label, lines = data
                        figure.text(0.066, y - 0.013, label.upper(), fontsize=7, color="#167a4a", fontweight="bold")
                        for line_index, line in enumerate(lines):
                            figure.text(0.066, y - 0.030 - line_index * 0.016, line, fontsize=9, color="#1c2922")
                    elif kind == "image":
                        heading, index, count, attachment = data
                        figure.text(0.055, 0.83, "REGISTRO FOTOGRÁFICO", fontsize=9, color="#167a4a", fontweight="bold")
                        figure.text(0.055, 0.805, f"{heading}  |  IMAGEM {index} DE {count}", fontsize=11, color="#1c2922", fontweight="bold")
                        filename = _report_wrapped(attachment.get("nome") or f"Imagem {index}", 55)
                        for line_index, line in enumerate(filename):
                            figure.text(0.055, 0.783 - line_index * 0.016, line, fontsize=8, color="#6d7871")
                        with Image.open(_resolve_data_file(attachment.get("arquivo"))) as source:
                            image = source.convert("RGB")
                        axes = figure.add_axes([0.055, 0.09, 0.89, 0.65])
                        axes.imshow(image)
                        axes.axis("off")
                pdf.savefig(figure)
        os.replace(temporary_path, report_path)
    except ReportGenerationError:
        raise
    except (OSError, ValueError, RuntimeError, TypeError) as error:
        raise ReportGenerationError("Não foi possível gerar o relatório PDF da OS.") from error
    finally:
        temporary_path.unlink(missing_ok=True)


def _order_lookup_result(record: dict) -> dict:
    result = dict(record)
    for key in ("imagens_abertura", "imagens_fechamento"):
        result[key] = [{"nome": image.get("nome", "")} for image in record.get(key, [])]
    result["tem_relatorio_pdf"] = bool(record.get("relatorio_pdf"))
    result.pop("relatorio_pdf", None)
    return result


def _backup_existing_database(path: Path) -> None:
    if not path.exists():
        return
    relative_path = path.resolve().relative_to(DATA_ROOT.resolve())
    timestamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
    backup_path = DATA_ROOT / "Backups" / relative_path.parent / f"{path.stem}_{timestamp}{path.suffix}"
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup_path)


def _write_database(path: Path, records: list[dict]) -> None:
    _write_json_file(path, records)


def _write_json_file(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup_existing_database(path)
    temporary_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary_path.open("w", encoding="utf-8", newline="\n") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")
    os.replace(temporary_path, path)


def _open_database_path(record: dict) -> Path:
    return _database_path(DATA_ROOT, "Registros OS", record["mes_abertura"], "OS")


def initialize_storage() -> None:
    current_month = datetime.now().astimezone().strftime("%Y-%m")
    monthly_databases = (
        _database_path(DATA_ROOT, "Registros OS", current_month, "OS"),
        _database_path(DATA_ROOT, "OS Executadas", current_month, "Executadas"),
        _database_path(DATA_ROOT, "Preventivas Programadas", current_month, "Preventivas"),
    )
    with WRITE_LOCK:
        for path in monthly_databases:
            if not path.exists():
                _write_database(path, [])
            else:
                _read_database(path)
        _read_configuration()


def _check_storage_readable() -> None:
    if not DATA_ROOT.is_dir():
        raise OSError("Diretório de dados indisponível.")
    current_month = datetime.now().astimezone().strftime("%Y-%m")
    with WRITE_LOCK:
        for folder, prefix in (
            ("Registros OS", "OS"),
            ("OS Executadas", "Executadas"),
            ("Preventivas Programadas", "Preventivas"),
        ):
            path = _database_path(DATA_ROOT, folder, current_month, prefix)
            if not path.is_file():
                raise OSError("Banco mensal indisponível.")
            _read_database(path)
        with CONFIG_PATH.open("r", encoding="utf-8") as file:
            config = json.load(file)
        if not isinstance(config, dict):
            raise ValueError("Configuração inválida.")


def _read_configuration() -> dict:
    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        config = json.load(file)
    if not isinstance(config, dict):
        raise ValueError("O arquivo de parâmetros da manutenção não contém um objeto JSON válido.")
    configured_workers = {normalize_profile_name(worker.get("nome")) for worker in config.get("manutentores", [])}
    for profile in _profiles_from_store().values():
        if profile.get("nivel") != "manutentor" or normalize_profile_name(profile.get("nome")) in configured_workers:
            continue
        config.setdefault("manutentores", []).append({
            "nome": profile["nome"],
            "funcao": profile.get("funcao", "Manutentor"),
            "ativo_meses": profile.get("ativo_meses", list(range(1, 13))),
            "turno_meses": profile.get("turno_meses", [profile.get("turno", "administrativo")] * 12),
        })
    return config


def _credentials_path() -> Path:
    return DATA_ROOT / "Configuracoes" / "credenciais_manutentores.json"


def _read_credentials_store() -> dict:
    path = _credentials_path()
    if not path.exists():
        return {"manutentores": {}, "perfis": {}}
    with path.open("r", encoding="utf-8") as file:
        credentials = json.load(file)
    if not isinstance(credentials, dict):
        raise ValueError("O arquivo de credenciais de acesso está inválido.")
    if not isinstance(credentials.get("manutentores", {}), dict):
        raise ValueError("O mapa legado de manutentores está inválido.")
    if not isinstance(credentials.get("perfis", {}), dict):
        raise ValueError("O cadastro de perfis está inválido.")
    if not isinstance(credentials.get("perfis_excluidos", []), list):
        raise ValueError("A lista de perfis excluídos está inválida.")
    credentials.setdefault("manutentores", {})
    credentials.setdefault("perfis", {})
    credentials.setdefault("perfis_excluidos", [])
    return credentials


def _profiles_from_store(store: dict | None = None) -> dict:
    store = store if store is not None else _read_credentials_store()
    profiles = {normalize_profile_name(name): dict(profile) for name, profile in store.get("perfis", {}).items()}
    excluded_profiles = {normalize_profile_name(name) for name in store.get("perfis_excluidos", [])}
    legacy_manager = store.get("gestao")
    if isinstance(legacy_manager, dict) and legacy_manager.get("digest"):
        name = normalize_profile_name(legacy_manager.get("nome") or "GESTAO")
        profiles.setdefault(name, {
            "nome": name,
            "nivel": "gestor",
            "permissoes": permissions_for("gestor"),
            "pin_hash": legacy_manager,
            "ativo": True,
        })
    elif isinstance(legacy_manager, dict) and legacy_manager.get("pin_hash"):
        name = normalize_profile_name(legacy_manager.get("nome") or "GESTAO")
        profiles.setdefault(name, {
            "nome": name,
            "nivel": "gestor",
            "permissoes": permissions_for("gestor"),
            "pin_hash": legacy_manager["pin_hash"],
            "ativo": True,
        })
    for name, pin_hash in store.get("manutentores", {}).items():
        normalized = normalize_profile_name(name)
        if normalized in excluded_profiles:
            continue
        if normalized not in profiles and isinstance(pin_hash, dict) and pin_hash.get("digest"):
            profiles[normalized] = {
                "nome": normalized,
                "nivel": "manutentor",
                "permissoes": permissions_for("manutentor"),
                "pin_hash": pin_hash,
                "ativo": True,
            }
    return profiles


def _profile_public(profile: dict) -> dict:
    role = normalize_role(profile.get("nivel", "solicitante"))
    return {
        "nome": profile["nome"],
        "nivel": role,
        "permissoes": permissions_for(role) if profile.get("principal") and role == "gestor" else permissions_for(role, profile.get("permissoes")),
        "principal": bool(profile.get("principal") and role == "gestor"),
        "pin_cadastrado": bool(profile.get("pin_hash")),
        "ativo": bool(profile.get("ativo", True)),
        "funcao": profile.get("funcao", ""),
        "turno": profile.get("turno", ""),
    }


def _active_manager_count(profiles: dict) -> int:
    return sum(
        1 for profile in profiles.values()
        if profile.get("nivel") == "gestor" and profile.get("ativo", True) and profile.get("pin_hash")
    )


def _as_bool(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {"true", "1", "sim", "yes", "on"}


def auth_status() -> dict:
    store = _read_credentials_store()
    profiles = _profiles_from_store(store)
    excluded_profiles = {normalize_profile_name(name) for name in store.get("perfis_excluidos", [])}
    config = _read_configuration()
    for worker in config.get("manutentores", []):
        name = normalize_profile_name(worker.get("nome"))
        if name in excluded_profiles:
            continue
        profiles.setdefault(name, {
            "nome": worker.get("nome", name),
            "nivel": "manutentor",
            "permissoes": permissions_for("manutentor"),
            "funcao": worker.get("funcao", ""),
            "ativo": True,
            "pin_hash": None,
        })
    public_profiles = [_profile_public(profile) for profile in sorted(profiles.values(), key=lambda item: item["nome"].casefold())]
    registered = sum(item["pin_cadastrado"] for item in public_profiles)
    manager_count = _active_manager_count(profiles)
    login_options = [
        {"nome": item["nome"], "nivel": item["nivel"]}
        for item in public_profiles
        if item["ativo"] and item["pin_cadastrado"]
    ]
    return {
        "perfis": public_profiles,
        "login_options": login_options,
        "permissoes": PERMISSIONS,
        "niveis": list(ROLE_PERMISSIONS),
        "cadastrados": registered,
        "total": len(public_profiles),
        "cadastro_pendente": any(not item["pin_cadastrado"] for item in public_profiles),
        "gestao_configurada": manager_count > 0,
        "requer_token_bootstrap": manager_count == 0,
    }


def bootstrap_management_pin(payload: dict) -> dict:
    global BOOTSTRAP_TOKEN_USED
    setup_token = str(payload.get("setup_token", ""))
    if BOOTSTRAP_TOKEN_USED or not secrets.compare_digest(setup_token, BOOTSTRAP_TOKEN):
        raise PermissionError("Código inicial inválido ou já utilizado. Consulte o terminal do servidor.")
    name = normalize_profile_name(payload.get("nome", ""))
    pin = validate_pin(payload.get("pin", ""))
    confirmation = validate_pin(payload.get("confirmacao_pin", ""))
    if not name or pin != confirmation:
        raise ValueError("Informe o nome do Gestor e confirme o mesmo PIN nos dois campos.")
    with WRITE_LOCK:
        store = _read_credentials_store()
        profiles = _profiles_from_store(store)
        if _active_manager_count(profiles):
            raise PermissionError("O PIN da gestão já foi configurado.")
        profile = {
            "nome": name,
            "nivel": "gestor",
            "principal": True,
            "permissoes": permissions_for("gestor"),
            "pin_hash": hash_pin(pin),
            "ativo": True,
            "cadastrado_em": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        store.setdefault("perfis", {})[name] = profile
        _write_json_file(_credentials_path(), store)
        BOOTSTRAP_TOKEN_USED = True
    return auth_status()


def authenticate_profile(name: str, pin: str) -> dict:
    normalized_name = normalize_profile_name(name)
    if not normalized_name:
        raise ValueError("Selecione um perfil cadastrado.")
    now = time.monotonic()
    attempts = [attempt for attempt in FAILED_PIN_ATTEMPTS.get(normalized_name, []) if now - attempt < PIN_LOCKOUT_WINDOW_SECONDS]
    FAILED_PIN_ATTEMPTS[normalized_name] = attempts
    if len(attempts) >= PIN_MAX_ATTEMPTS:
        raise PermissionError("Muitas tentativas. Aguarde 5 minutos antes de tentar novamente.")
    profile = _profiles_from_store().get(normalized_name)
    stored_hash = profile.get("pin_hash") if profile else None
    if not profile or not profile.get("ativo", True) or not stored_hash:
        raise PermissionError("Perfil inativo ou sem PIN cadastrado.")
    if not verify_pin(pin, stored_hash):
        attempts.append(now)
        FAILED_PIN_ATTEMPTS[normalized_name] = attempts
        raise PermissionError("PIN incorreto.")
    FAILED_PIN_ATTEMPTS.pop(normalized_name, None)
    profile["permissoes"] = permissions_for(profile.get("nivel", "solicitante"), profile.get("permissoes"))
    return profile


def login_profile(name: str, pin: str) -> dict:
    profile = authenticate_profile(name, pin)
    session_token = secrets.token_urlsafe(32)
    expires_at = time.time() + SESSION_DURATION_SECONDS
    ACTIVE_SESSIONS[session_token] = {"nome": profile["nome"], "expira_em": expires_at}
    return {"token": session_token, "expira_em": expires_at, "perfil": _profile_public(profile)}


def session_profile(session_token: str | None) -> dict | None:
    if not session_token:
        return None
    session = ACTIVE_SESSIONS.get(session_token)
    if not session:
        return None
    if time.time() >= session["expira_em"]:
        ACTIVE_SESSIONS.pop(session_token, None)
        return None
    profile = _profiles_from_store().get(normalize_profile_name(session["nome"]))
    if not profile or not profile.get("ativo", True) or not profile.get("pin_hash"):
        ACTIVE_SESSIONS.pop(session_token, None)
        return None
    profile["permissoes"] = permissions_for(profile.get("nivel", "solicitante"), profile.get("permissoes"))
    return profile


def require_permission(profile: dict | None, permission: str) -> dict:
    if profile is None:
        raise PermissionError("Entre com seu perfil para acessar esta área.")
    if not has_permission(profile, permission):
        raise PermissionError("Seu nível de acesso não permite esta ação.")
    return profile


def _check_worker_code_unique(code: str, profiles: dict, exclude_name: str = "") -> None:
    for name, profile in profiles.items():
        if name != exclude_name and profile.get("nivel") == "manutentor" and verify_pin(code, profile.get("pin_hash") or {}):
            raise ValueError("Este código de liberação já pertence a outro manutentor.")


def register_profile(payload: dict, actor: dict) -> dict:
    require_permission(actor, "register_people")
    name = normalize_profile_name(payload.get("nome"))
    if not name:
        raise ValueError("Informe o nome da pessoa.")
    role = normalize_role(payload.get("nivel"))
    can_manage_profiles = actor.get("nivel") == "gestor" and has_permission(actor, "manage_profiles")
    if not can_manage_profiles and role != "manutentor":
        raise PermissionError("Supervisor pode cadastrar manutentores, mas não alterar níveis de acesso.")
    if not can_manage_profiles and payload.get("permissoes") is not None:
        raise PermissionError("Somente um Gestor pode definir permissões personalizadas.")
    principal = _as_bool(payload.get("principal"), False)
    if principal and not actor.get("principal"):
        raise PermissionError("Somente um Gestor principal pode cadastrar outro Gestor principal.")
    if principal and (role != "gestor" or not _as_bool(payload.get("ativo"), True)):
        raise ValueError("O Gestor principal deve ser um Gestor ativo.")
    validate_credential = validate_worker_code if role == "manutentor" else validate_pin
    pin = validate_credential(payload.get("pin", ""))
    confirmation = validate_credential(payload.get("confirmacao_pin", ""))
    if pin != confirmation:
        raise ValueError("Os dois campos precisam conter o mesmo PIN.")
    selected_permissions = permissions_for(role, payload.get("permissoes") if can_manage_profiles else None)
    if principal:
        selected_permissions = permissions_for("gestor")
    if role != "gestor":
        selected_permissions = [permission for permission in selected_permissions if permission not in {"manage_profiles", "delete_profiles"}]
    configured_turns = _read_configuration().get("turnos", [])
    selected_turn = next((shift for shift in configured_turns if str(shift.get("id")) == str(payload.get("turno", "administrativo"))), None)
    if selected_turn is None:
        selected_turn = next((shift for shift in configured_turns if str(shift.get("id")) == "administrativo"), None)
    if selected_turn is None:
        raise ValueError("O turno selecionado não está cadastrado.")
    with WRITE_LOCK:
        store = _read_credentials_store()
        profiles = _profiles_from_store(store)
        if name in profiles and profiles[name].get("pin_hash"):
            raise ValueError("Esse perfil já está cadastrado. Use a edição de acessos da Gestão.")
        if role == "manutentor":
            _check_worker_code_unique(pin, profiles)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        profile = {
            "nome": name,
            "nivel": role,
            "principal": principal,
            "permissoes": selected_permissions,
            "pin_hash": hash_pin(pin),
            "ativo": _as_bool(payload.get("ativo"), True),
            "funcao": str(payload.get("funcao", "")).strip()[:100],
            "turno": selected_turn["nome"],
            "ativo_meses": list(range(1, 13)),
            "turno_meses": [selected_turn["id"]] * 12,
            "cadastrado_em": now,
            "alterado_em": now,
        }
        store.setdefault("perfis", {})[name] = profile
        store["perfis_excluidos"] = [item for item in store.get("perfis_excluidos", []) if normalize_profile_name(item) != name]
        _write_json_file(_credentials_path(), store)
    return _profile_public(profile)


def update_profile(profile_name: str, payload: dict, actor: dict) -> dict:
    if actor.get("nivel") != "gestor":
        raise PermissionError("Somente um Gestor pode alterar níveis e permissões.")
    require_permission(actor, "manage_profiles")
    normalized_name = normalize_profile_name(profile_name)
    with WRITE_LOCK:
        store = _read_credentials_store()
        profiles = _profiles_from_store(store)
        profile = profiles.get(normalized_name)
        if profile is None:
            roster_profile = next((
                worker for worker in _read_configuration().get("manutentores", [])
                if normalize_profile_name(worker.get("nome")) == normalized_name
            ), None)
            if roster_profile is None:
                raise KeyError("Perfil não encontrado.")
            profile = {
                "nome": roster_profile["nome"],
                "nivel": "manutentor",
                "permissoes": permissions_for("manutentor"),
                "pin_hash": None,
                "ativo": True,
                "funcao": roster_profile.get("funcao", "Manutentor"),
                "turno": "administrativo",
                "ativo_meses": roster_profile.get("ativo_meses", list(range(1, 13))),
                "turno_meses": roster_profile.get("turno_meses", []),
            }
        if not profile.get("pin_hash") and not payload.get("pin"):
            raise KeyError("Perfil não encontrado.")
        if not has_permission(actor, "manage_profiles") and ("nivel" in payload or "permissoes" in payload or "pin" in payload or "ativo" in payload):
            raise PermissionError("Seu nível permite somente atualizar dados operacionais do manutentor.")
        next_role = normalize_role(payload.get("nivel", profile["nivel"]))
        next_principal = _as_bool(payload.get("principal"), profile.get("principal", False))
        if next_principal != bool(profile.get("principal", False)) and not actor.get("principal"):
            raise PermissionError("Somente um Gestor principal pode alterar essa classificação.")
        if next_role == "manutentor" and profile.get("nivel") != "manutentor" and not payload.get("pin"):
            raise ValueError("Defina um código de liberação para o manutentor.")
        if next_principal and next_role != "gestor":
            raise ValueError("O Gestor principal deve ter nível Gestor.")
        next_permissions = permissions_for(next_role, payload.get("permissoes", profile.get("permissoes")))
        if next_role != "gestor":
            next_permissions = [permission for permission in next_permissions if permission not in {"manage_profiles", "delete_profiles"}]
        next_active = _as_bool(payload.get("ativo"), profile.get("ativo", True))
        if profile.get("principal"):
            if not actor.get("principal"):
                raise PermissionError("Somente o Gestor principal pode alterar seu próprio cadastro.")
            if not next_principal or next_role != "gestor" or not next_active or set(next_permissions) != set(PERMISSIONS):
                raise ValueError("O Gestor principal deve permanecer ativo com todos os acessos.")
        elif next_principal:
            if not next_active:
                raise ValueError("O Gestor principal deve ser um Gestor ativo.")
            next_permissions = permissions_for("gestor")
        selected_turn = None
        if "turno" in payload:
            selected_turn = next((shift for shift in _read_configuration().get("turnos", []) if str(shift.get("id")) == str(payload["turno"])), None)
            if selected_turn is None:
                raise ValueError("O turno selecionado não está cadastrado.")
        auth_changed = (
            next_role != profile.get("nivel")
            or next_principal != bool(profile.get("principal", False))
            or next_permissions != profile.get("permissoes", [])
            or next_active != profile.get("ativo", True)
            or bool(payload.get("pin"))
        )
        if profile.get("nivel") == "gestor" and (next_role != "gestor" or not next_active):
            if _active_manager_count(profiles) <= 1:
                raise ValueError("Não é possível remover o último Gestor ativo.")
        profile.update(
            nivel=next_role,
            principal=next_principal,
            permissoes=next_permissions,
            ativo=next_active,
            funcao=str(payload.get("funcao", profile.get("funcao", ""))).strip()[:100],
            turno=selected_turn["nome"] if selected_turn else profile.get("turno", "Administrativo"),
            alterado_em=datetime.now().astimezone().isoformat(timespec="seconds"),
        )
        if selected_turn:
            profile["turno_meses"] = [selected_turn["id"]] * 12
        replacement_pin = str(payload.get("pin", ""))
        confirmation = str(payload.get("confirmacao_pin", ""))
        if confirmation and not replacement_pin:
            raise ValueError("Informe a nova senha ou código antes de confirmar.")
        if replacement_pin:
            validate_credential = validate_worker_code if next_role == "manutentor" else validate_pin
            replacement_pin = validate_credential(replacement_pin)
            confirmation = validate_credential(confirmation)
            if replacement_pin != confirmation:
                raise ValueError("Os dois campos precisam conter o mesmo PIN.")
            if next_role == "manutentor":
                _check_worker_code_unique(replacement_pin, profiles, normalized_name)
            profile["pin_hash"] = hash_pin(replacement_pin)
        store.setdefault("perfis", {})[normalized_name] = profile
        legacy_manager = store.get("gestao", {})
        legacy_name = normalize_profile_name(legacy_manager.get("nome") or "GESTAO") if isinstance(legacy_manager, dict) else ""
        if legacy_name == normalized_name:
            store.pop("gestao", None)
        _write_json_file(_credentials_path(), store)
        if auth_changed:
            revoked = [token for token, session in ACTIVE_SESSIONS.items() if normalize_profile_name(session["nome"]) == normalized_name]
            for token in revoked:
                ACTIVE_SESSIONS.pop(token, None)
    return _profile_public(profile)


def delete_profile(profile_name: str, actor: dict) -> dict:
    if actor.get("nivel") != "gestor":
        raise PermissionError("Somente um Gestor pode excluir perfis cadastrados.")
    require_permission(actor, "delete_profiles")
    normalized_name = normalize_profile_name(profile_name)
    with WRITE_LOCK:
        store = _read_credentials_store()
        profiles = _profiles_from_store(store)
        profile = profiles.get(normalized_name)
        if profile is None:
            roster_profile = next((
                worker for worker in _read_configuration().get("manutentores", [])
                if normalize_profile_name(worker.get("nome")) == normalized_name
            ), None)
            if roster_profile is None:
                raise KeyError("Perfil não encontrado.")
            profile = {"nome": roster_profile["nome"], "nivel": "manutentor", "pin_hash": None}
        if profile.get("principal"):
            raise ValueError("O Gestor principal não pode ser excluído.")
        if profile.get("nivel") == "gestor" and _active_manager_count(profiles) <= 1:
            raise ValueError("Não é possível excluir o último Gestor ativo.")
        if normalize_profile_name(actor.get("nome")) == normalized_name:
            raise ValueError("Entre com outro Gestor antes de excluir seu próprio perfil.")
        store.setdefault("perfis", {}).pop(normalized_name, None)
        store.setdefault("manutentores", {}).pop(normalized_name, None)
        legacy_manager = store.get("gestao", {})
        legacy_name = normalize_profile_name(legacy_manager.get("nome") or "GESTAO") if isinstance(legacy_manager, dict) else ""
        if legacy_name == normalized_name:
            store.pop("gestao", None)
        excluded_profiles = store.setdefault("perfis_excluidos", [])
        if normalized_name not in {normalize_profile_name(item) for item in excluded_profiles}:
            excluded_profiles.append(normalized_name)
        _write_json_file(_credentials_path(), store)
        revoked = [token for token, session in ACTIVE_SESSIONS.items() if normalize_profile_name(session["nome"]) == normalized_name]
        for token in revoked:
            ACTIVE_SESSIONS.pop(token, None)
    return {"excluido": normalized_name}


def authenticate_management(pin: str) -> None:
    managers = [profile for profile in _profiles_from_store().values() if profile.get("nivel") == "gestor" and profile.get("ativo", True)]
    if not any(verify_pin(pin, profile.get("pin_hash", {})) for profile in managers):
        raise PermissionError("PIN da gestão incorreto.")


def authenticate_profile(name: str, pin: str) -> dict:
    normalized_name = normalize_profile_name(name)
    if not normalized_name:
        raise ValueError("Selecione um perfil cadastrado.")
    with WRITE_LOCK:
        now = time.monotonic()
        attempts = [attempt for attempt in FAILED_PIN_ATTEMPTS.get(normalized_name, []) if now - attempt < PIN_LOCKOUT_WINDOW_SECONDS]
        FAILED_PIN_ATTEMPTS[normalized_name] = attempts
        if len(attempts) >= PIN_MAX_ATTEMPTS:
            raise PermissionError("Muitas tentativas. Aguarde 5 minutos antes de tentar novamente.")
        store = _read_credentials_store()
        profile = _profiles_from_store(store).get(normalized_name)
        stored_hash = profile.get("pin_hash") if profile else None
        if not profile or not profile.get("ativo", True) or not stored_hash:
            raise PermissionError("Perfil inativo ou sem PIN cadastrado.")
        if not verify_pin(pin, stored_hash):
            attempts.append(now)
            FAILED_PIN_ATTEMPTS[normalized_name] = attempts
            raise PermissionError("PIN incorreto.")
        FAILED_PIN_ATTEMPTS.pop(normalized_name, None)
        profile["permissoes"] = permissions_for(profile.get("nivel", "solicitante"), profile.get("permissoes"))
        return profile


def login_profile(name: str, pin: str) -> dict:
    profile = authenticate_profile(name, pin)
    session_token = secrets.token_urlsafe(32)
    expires_at = time.time() + SESSION_DURATION_SECONDS
    ACTIVE_SESSIONS[session_token] = {"nome": profile["nome"], "expira_em": expires_at}
    return {"token": session_token, "expira_em": expires_at, "perfil": _profile_public(profile)}


def login_worker_code(code: str) -> dict:
    attempt_key = "\0worker-code-login"
    with WRITE_LOCK:
        now = time.monotonic()
        attempts = [attempt for attempt in FAILED_PIN_ATTEMPTS.get(attempt_key, []) if now - attempt < PIN_LOCKOUT_WINDOW_SECONDS]
        FAILED_PIN_ATTEMPTS[attempt_key] = attempts
        if len(attempts) >= PIN_MAX_ATTEMPTS:
            raise PermissionError("Muitas tentativas. Aguarde 5 minutos antes de tentar novamente.")
        profiles = _profiles_from_store()
        matches = [profile for profile in profiles.values() if profile.get("nivel") == "manutentor" and verify_pin(code, profile.get("pin_hash") or {})]
        if len(matches) != 1 or not matches[0].get("ativo", True):
            attempts.append(now)
            raise PermissionError("Código inválido ou manutentor inativo.")
        FAILED_PIN_ATTEMPTS.pop(attempt_key, None)
        return login_profile(matches[0]["nome"], code)


def get_session_profile(session_token: str | None) -> dict | None:
    if not session_token:
        return None
    session = ACTIVE_SESSIONS.get(session_token)
    if not session:
        return None
    if time.time() >= session["expira_em"]:
        ACTIVE_SESSIONS.pop(session_token, None)
        return None
    profile = _profiles_from_store().get(normalize_profile_name(session["nome"]))
    if not profile or not profile.get("ativo", True) or not profile.get("pin_hash"):
        ACTIVE_SESSIONS.pop(session_token, None)
        return None
    return profile


def _require_permission(profile: dict | None, permission: str) -> dict:
    if profile is None:
        raise PermissionError("Entre com seu perfil para acessar esta área.")
    if not has_permission(profile, permission):
        raise PermissionError("Seu nível de acesso não permite esta ação.")
    return profile


def _assigned_shift_name(maintainer: str, work_date: str, config: dict) -> str | None:
    try:
        month = datetime.strptime(work_date, "%Y-%m-%d").month
    except ValueError:
        return None
    worker = next((
        item for item in config.get("manutentores", [])
        if " ".join(item.get("nome", "").upper().split()) == " ".join(maintainer.upper().split())
    ), None)
    if worker is None or month not in worker.get("ativo_meses", []):
        return None
    assignments = worker.get("turno_meses", [])
    if len(assignments) < month:
        return None
    shift_id = assignments[month - 1]
    shift = next((item for item in config.get("turnos", []) if str(item.get("id")) == str(shift_id)), None)
    return shift.get("nome") if shift else None


def _all_open_records(include_deleted: bool = False) -> list[dict]:
    root = DATA_ROOT / "Registros OS"
    records = []
    if root.exists():
        for path in root.glob("*/*/OS_*.json"):
            records.extend(_read_database(path))
    return records if include_deleted else [record for record in records if not record.get("excluida")]


def _order_database_paths() -> list[Path]:
    return [
        *(DATA_ROOT / "Registros OS").glob("*/*/OS_*.json"),
        *(DATA_ROOT / "OS Executadas").glob("*/*/Executadas_*.json"),
        *(DATA_ROOT / "OS Excluidas").glob("*/*/Excluidas_*.json"),
    ]


def _all_order_records(include_deleted: bool = False) -> list[dict]:
    records: dict[str, dict] = {}
    for path in _order_database_paths():
        archived = path.is_relative_to(DATA_ROOT / "OS Executadas")
        for record in _read_database(path):
            order_id = record["id"]
            previous = records.get(order_id)
            if previous is None or (archived and previous.get("status") != "fechada" and record.get("status") == "fechada"):
                records[order_id] = record
    result = list(records.values())
    return result if include_deleted else [record for record in result if not record.get("excluida")]


def _all_preventive_records() -> list[dict]:
    root = DATA_ROOT / "Preventivas Programadas"
    records = []
    if root.exists():
        for path in root.glob("*/*/Preventivas_*.json"):
            records.extend(_read_database(path))
    return records


def _order_times(record: dict) -> dict:
    """Day/hour/minute breakdown of the order: waits (initial and between shifts) and active time."""
    timeline = order_timeline(record)

    def minutes(hours: float | None) -> int | None:
        return None if hours is None else round(hours * 60)

    initial_wait = timeline["chegada_h"] if timeline["chegada_h"] is not None else timeline["espera_agora_h"] if timeline["inicio"] is None else None
    return {
        "espera_inicial_min": minutes(initial_wait),
        "espera_entre_turnos_min": minutes(timeline["espera_turno_h"]),
        "atuacao_min": minutes(timeline["atuacao_h"]),
        "total_min": minutes(timeline["total_h"]),
        "encerrada": timeline["encerrada"],
        "calculado_em": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def list_orders() -> list[dict]:
    with WRITE_LOCK:
        records = _all_order_records()
    records = [{**record, "tempos": _order_times(record)} for record in records]
    return sorted(
        records,
        key=lambda record: (record.get("data_abertura", ""), record.get("hora_abertura", ""), record.get("numero", 0)),
        reverse=True,
    )


def list_public_open_orders() -> list[dict]:
    result = []
    for order in reversed(list_orders()):
        status = order.get("status")
        if status not in {"aberta", "em_andamento", "aguardando_retomada"}:
            continue
        opening = f"{order.get('data_abertura', '')}T{order.get('hora_abertura', '')}"
        waiting_since = opening if status == "aberta" else None
        if status == "aguardando_retomada":
            handoff = next((event for event in reversed(order.get("eventos") or []) if event.get("tipo") == "passagem_turno" and event.get("em")), None)
            waiting_since = handoff["em"] if handoff else order.get("atualizada_em") or opening
        people = list(dict.fromkeys(
            name for name in [*(order.get("manutentores") or []), order.get("manutentor"),
                              *(session.get("manutentor") for session in (order.get("atendimentos") or []))]
            if isinstance(name, str) and name.strip()
        ))
        result.append({
            "id": order.get("id", ""),
            "maquina": order.get("maquina", ""),
            "solicitante": order.get("solicitante", ""),
            "aberta_por": order.get("aberta_por", ""),
            "natureza_manutencao": order.get("natureza_manutencao", ""),
            "data_abertura": order.get("data_abertura", ""),
            "hora_abertura": order.get("hora_abertura", ""),
            "status": status,
            "manutentores": people,
            "aguardando_desde": waiting_since,
        })
    return result


def create_order(payload: dict, actor: dict | None = None) -> dict:
    if actor is not None and actor.get("nivel") == "manutentor":
        raise PermissionError("Manutentores não podem abrir ordens de serviço.")
    machine = str(payload.get("maquina", "")).strip()
    symptoms = str(payload.get("sintomas", "")).strip()
    if not machine or not symptoms:
        raise ValueError("Informe a máquina e a descrição do problema.")
    requester = str(payload.get("solicitante") or "").strip()
    if not requester:
        raise ValueError("Informe o nome do solicitante.")
    if len(requester) > 120:
        raise ValueError("O nome do solicitante deve ter no máximo 120 caracteres.")
    nature = str(payload.get("natureza_manutencao", "")).strip().casefold()
    nature = {"elétrica": "Elétrica", "eletrica": "Elétrica", "mecânica": "Mecânica", "mecanica": "Mecânica"}.get(nature)
    if not nature:
        raise ValueError("Selecione se a manutenção é elétrica ou mecânica.")
    opening_images = _prepare_order_images(payload.get("imagens_abertura"), "abertura")

    opened_at = datetime.now().astimezone()
    opening_date = str(payload.get("data_abertura") or opened_at.date().isoformat())
    try:
        parsed_date = datetime.strptime(opening_date, "%Y-%m-%d").date()
    except ValueError as error:
        raise ValueError("A data de abertura é inválida.") from error
    opening_time = str(payload.get("hora_abertura") or opened_at.strftime("%H:%M"))
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", opening_time):
        raise ValueError("A hora de abertura é inválida.")
    stop_value = "Sim" if str(payload.get("parada", "Não")).strip().upper() in {"SIM", "S", "YES", "TRUE", "1"} else "Não"
    priority = str(payload.get("prioridade", "MÉDIA")).strip().upper()
    priority = {"NORMAL": "MÉDIA", "URGENTE": "ALTA"}.get(priority, priority)
    if priority not in {"ALTA", "MÉDIA", "BAIXA"}:
        raise ValueError("Selecione uma prioridade válida: Alta, Média ou Baixa.")

    with WRITE_LOCK:
        requester_key = unicodedata.normalize("NFKD", normalize_profile_name(requester))
        requester_key = "".join(character for character in requester_key if not unicodedata.combining(character))
        for profile in auth_status()["perfis"]:
            name_key = unicodedata.normalize("NFKD", normalize_profile_name(profile["nome"]))
            name_key = "".join(character for character in name_key if not unicodedata.combining(character))
            if profile["nivel"] == "manutentor" and name_key == requester_key:
                raise PermissionError("Manutentores cadastrados não podem abrir ordens de serviço.")
        existing = _all_order_records(include_deleted=True)
        number = max((int(record.get("numero", 0)) for record in existing), default=0) + 1
        year_month = parsed_date.strftime("%Y-%m")
        config = _read_configuration()
        record = {
            "id": f"OS {number:02d}",
            "numero": number,
            "status": "aberta",
            "mes_abertura": year_month,
            "data_abertura": parsed_date.isoformat(),
            "hora_abertura": opening_time,
            "solicitante": requester[:120],
            "aberta_por": actor.get("nome") if actor else requester[:120],
            "maquina": machine[:160],
            "maquina_kpi": canonical_machine_name(machine, config),
            "parada": stop_value,
            "tipo_manutencao": str(payload.get("tipo_manutencao", "Corretiva")),
            "natureza_manutencao": nature,
            "prioridade": priority,
            "componente": str(payload.get("componente", "")).strip()[:160],
            "sintomas": symptoms[:2000],
            "observacao_abertura": str(payload.get("observacao", "")).strip()[:2000],
            "imagens_abertura": [],
            "manutentores": [],
            "numero_manutentores": 0,
            "acao_preventiva": str(payload.get("acao_preventiva", "Não")).strip(),
            "turno_abertura": None,
            "criada_em": opened_at.isoformat(timespec="seconds"),
            "atualizada_em": opened_at.isoformat(timespec="seconds"),
            "eventos": [{"tipo": "abertura", "em": opened_at.isoformat(timespec="seconds"), "usuario": str(payload.get("solicitante", "")).strip()[:120]}],
        }
        record["turno_abertura"] = classify_opening_shift(record, config)
        record["tempos"] = _order_times(record)
        path = _open_database_path(record)
        records = _read_database(path)
        records.append(record)
        saved_image_files = []
        committed = False
        try:
            record["imagens_abertura"], saved_image_files = _save_order_images(
                opening_images,
                number,
                record["data_abertura"],
                "abertura",
            )
            _write_database(path, records)
            committed = True
        finally:
            if not committed:
                _remove_files(saved_image_files)
    return record


def _find_record(order_id: str) -> tuple[Path, list[dict], int]:
    found = None
    for path in _order_database_paths():
        records = _read_database(path)
        for index, record in enumerate(records):
            if record.get("id") != order_id:
                continue
            if found is None or (found[1][found[2]].get("status") != "fechada" and record.get("status") == "fechada"):
                found = (path, records, index)
    if found is not None and not found[1][found[2]].get("excluida"):
        return found
    raise KeyError("OS não encontrada.")


def _copy_order_images_to_archive(record: dict, directory: Path) -> tuple[dict, list[Path], list[Path]]:
    archived = copy.deepcopy(record)
    created: list[Path] = []
    originals: list[Path] = []
    try:
        for key, stage in (("imagens_abertura", "abertura"), ("imagens_fechamento", "baixa")):
            for index, image in enumerate(archived.get(key) or [], start=1):
                source = _resolve_data_file(image.get("arquivo"))
                target = directory / "Imagens" / f"OS_{int(record['numero']):02d}_{stage}_{index:02d}.jpg"
                if source != target.resolve():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists() and source.read_bytes() != target.read_bytes():
                        digest = hashlib.sha256(source.read_bytes()).hexdigest()
                        target = target.with_name(f"{target.stem}_{digest}{target.suffix}")
                    if target.exists() and source.read_bytes() != target.read_bytes():
                        raise OSError(f"Imagem de arquivo já existe com conteúdo diferente: {target}")
                    if not target.exists():
                        with source.open("rb") as source_file, target.open("xb") as target_file:
                            created.append(target)
                            shutil.copyfileobj(source_file, target_file)
                    if source.is_relative_to((DATA_ROOT / "Registros OS").resolve()):
                        originals.append(source)
                image["arquivo"] = target.relative_to(DATA_ROOT).as_posix()
    except (OSError, ValueError, KeyError):
        _remove_files(created)
        raise
    return archived, created, originals


def _remove_archived_originals(paths: list[Path]) -> list[str]:
    failures = []
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            print(f"Não foi possível remover a imagem já arquivada {path}: {error}")
            failures.append(path.name)
    return failures


def _archive_legacy_completed_orders() -> None:
    with WRITE_LOCK:
        completed_by_id = {
            item["id"]: item
            for archive_path in (DATA_ROOT / "OS Executadas").glob("*/*/Executadas_*.json")
            for item in _read_database(archive_path)
            if item.get("status") == "fechada"
        }
        for path in (DATA_ROOT / "Registros OS").glob("*/*/OS_*.json"):
            records = _read_database(path)
            for record in list(records):
                previous = completed_by_id.get(record.get("id"), {})
                if record.get("status") != "fechada" and not previous:
                    continue
                source_record = record if record.get("status") == "fechada" else previous
                try:
                    closing_month = datetime.strptime(source_record["data_fechamento"], "%Y-%m-%d").strftime("%Y-%m")
                except (KeyError, TypeError, ValueError) as error:
                    raise ValueError(f"Data de encerramento inválida na {record.get('id', 'OS')}; arquivamento interrompido.") from error
                archive_path = _database_path(DATA_ROOT, "OS Executadas", closing_month, "Executadas")
                archived_records = _read_database(archive_path)
                previous = next((item for item in archived_records if item.get("id") == record.get("id")), {})
                merged = {**previous, **source_record}
                if source_record is record:
                    for key in ("imagens_abertura", "imagens_fechamento"):
                        images = []
                        seen: set[tuple[bytes, str]] = set()
                        for image in [*(record.get(key) or []), *(previous.get(key) or [])]:
                            identity = (hashlib.sha256(_resolve_data_file(image.get("arquivo")).read_bytes()).digest(), str(image.get("nome") or ""))
                            if identity not in seen:
                                seen.add(identity)
                                images.append(image)
                        merged[key] = images
                if previous.get("excluida"):
                    merged.update(excluida=True, exclusao=previous.get("exclusao"))
                archived, created, originals = _copy_order_images_to_archive(merged, archive_path.parent)
                archive_written = False
                report_path = None
                report_preexisting = False
                try:
                    if source_record is not record:
                        for key in ("imagens_abertura", "imagens_fechamento"):
                            for old_image, archived_image in zip(record.get(key) or [], archived.get(key) or []):
                                old_path = _resolve_data_file(old_image.get("arquivo"))
                                archive_image_path = _resolve_data_file(archived_image.get("arquivo"))
                                if old_path.is_relative_to((DATA_ROOT / "Registros OS").resolve()) and old_path.exists() and old_path.read_bytes() == archive_image_path.read_bytes():
                                    originals.append(old_path)
                        old_directory = _open_database_path(record).parent / "Imagens"
                        for key, stage in (("imagens_abertura", "abertura"), ("imagens_fechamento", "baixa")):
                            for image_index, image in enumerate(archived.get(key) or [], start=1):
                                old_path = old_directory / f"OS_{int(record['numero']):02d}_{stage}_{image_index:02d}.jpg"
                                archive_image_path = _resolve_data_file(image.get("arquivo"))
                                if old_path.exists() and old_path.read_bytes() == archive_image_path.read_bytes():
                                    originals.append(old_path)
                    if not archived.get("excluida"):
                        report_path = archive_path.parent / f"OS_{int(source_record['numero']):02d}_{source_record['data_fechamento']}.pdf"
                        report_preexisting = report_path.exists()
                        archived["relatorio_pdf"] = report_path.relative_to(DATA_ROOT).as_posix()
                        _create_order_report_pdf(archived, report_path)
                    archived_records = [item for item in archived_records if item.get("id") != record.get("id")]
                    archived_records.append(archived)
                    _write_database(archive_path, archived_records)
                    archive_written = True
                    records = [item for item in records if item.get("id") != record.get("id")]
                    _write_database(path, records)
                finally:
                    if not archive_written:
                        _remove_files(created)
                        if report_path is not None and not report_preexisting:
                            report_path.unlink(missing_ok=True)
                failures = _remove_archived_originals(originals)
                if failures:
                    print(f"Arquivamento concluído; imagens antigas não removidas: {', '.join(failures)}")


def _archive_deleted_active_orders(order_id: str | None = None) -> None:
    with WRITE_LOCK:
        for path in (DATA_ROOT / "Registros OS").glob("*/*/OS_*.json"):
            records = _read_database(path)
            for record in list(records):
                if not record.get("excluida") or (order_id is not None and record.get("id") != order_id):
                    continue
                archive_path = _database_path(DATA_ROOT, "OS Excluidas", record["mes_abertura"], "Excluidas")
                archived_records = _read_database(archive_path)
                archived, created, originals = _copy_order_images_to_archive(record, archive_path.parent)
                archive_written = False
                try:
                    archived_records = [item for item in archived_records if item.get("id") != record.get("id")]
                    archived_records.append(archived)
                    _write_database(archive_path, archived_records)
                    archive_written = True
                    records = [item for item in records if item.get("id") != record.get("id")]
                    _write_database(path, records)
                finally:
                    if not archive_written:
                        _remove_files(created)
                failures = _remove_archived_originals(originals)
                if failures:
                    print(f"OS excluída arquivada; imagens antigas não removidas: {', '.join(failures)}")


def delete_order(order_id: str, actor: dict | None) -> dict:
    if not actor or actor.get("nivel") != "gestor":
        raise PermissionError("Somente um Gestor pode excluir ordens de serviço.")
    with WRITE_LOCK:
        _find_record(order_id)
        deletion = {"por": actor["nome"], "em": datetime.now().astimezone().isoformat(timespec="seconds")}
        for path in _order_database_paths():
            records = _read_database(path)
            changed = False
            for record in records:
                if record.get("id") == order_id:
                    record.update(excluida=True, exclusao=deletion)
                    changed = True
            if changed:
                _write_database(path, records)
        _archive_deleted_active_orders(order_id)
    return {"excluida": order_id}


def _ensure_attendances(record: dict) -> list[dict]:
    sessions = record.get("atendimentos")
    if isinstance(sessions, list):
        return sessions
    names = record.get("manutentores") or ([record.get("manutentor")] if record.get("manutentor") else [])
    sessions = []
    for name in dict.fromkeys(str(value).strip() for value in names if str(value).strip()):
        if not record.get("data_inicio"):
            continue
        session = {
            "manutentor": name,
            "status": "concluido" if record.get("status") == "fechada" else "em_andamento",
            "data_inicio": record.get("data_inicio"),
            "hora_inicio": record.get("hora_inicio"),
            "data_fim": record.get("data_fechamento") if record.get("status") == "fechada" else None,
            "hora_fim": record.get("hora_fechamento") if record.get("status") == "fechada" else None,
            "turno_inicio": record.get("turno_abertura"),
            "observacao_inicio": "Sessão migrada do registro anterior.",
        }
        sessions.append(session)
    record["atendimentos"] = sessions
    return sessions


def _authenticate_action(payload: dict, permission: str, actor: dict | None = None) -> dict:
    if actor is not None and actor.get("nivel") in {"gestor", "supervisor"}:
        return require_permission(actor, permission)
    authenticated = authenticate_profile(payload.get("manutentor"), payload.get("pin", ""))
    if actor and normalize_profile_name(actor.get("nome")) != normalize_profile_name(authenticated.get("nome")):
        raise PermissionError("A ação deve ser confirmada pelo perfil autenticado nesta sessão.")
    return require_permission(authenticated, permission)


def start_order(order_id: str, payload: dict, actor: dict | None = None) -> dict:
    authenticated = _authenticate_action(payload, "assume_os", actor)
    maintainer = authenticated["nome"]
    is_technical_attendance = authenticated.get("nivel") == "manutentor"
    with WRITE_LOCK:
        path, records, index = _find_record(order_id)
        record = records[index]
        if record["status"] == "fechada":
            raise ValueError("Uma OS encerrada não pode ser retomada.")
        if record["status"] == "aguardando_retomada" and record.get("proximo_turno"):
            assigned_shift = _assigned_shift_name(maintainer, record.get("data_abertura", ""), _read_configuration())
            if assigned_shift and assigned_shift.casefold() != record["proximo_turno"].casefold():
                raise PermissionError(f"Esta OS foi passada para {record['proximo_turno']}.")
        sessions = _ensure_attendances(record)
        if any(session.get("manutentor", "").upper() == maintainer.upper() and session.get("status") == "em_andamento" for session in sessions):
            raise ValueError("Você já está registrado como ativo nesta OS.")
        started_at = datetime.now().astimezone()
        started_date = started_at.date().isoformat()
        started_time = started_at.strftime("%H:%M")
        config = _read_configuration()
        is_resumption = record["status"] == "aguardando_retomada"
        session = {
            "manutentor": maintainer,
            "status": "em_andamento",
            "data_inicio": started_date,
            "hora_inicio": started_time,
            "data_fim": None,
            "hora_fim": None,
            "turno_inicio": classify_opening_shift({"data_abertura": started_date, "hora_abertura": started_time}, config),
            "observacao_inicio": str(payload.get("observacao", "")).strip()[:2000],
            "nivel_responsavel": authenticated.get("nivel"),
            "atendimento_tecnico": is_technical_attendance,
        }
        sessions.append(session)
        technical_names = [item["manutentor"] for item in sessions if item.get("atendimento_tecnico", True)]
        maintainers = list(dict.fromkeys([*(record.get("manutentores", [])), *technical_names]))
        record.update({
            "status": "em_andamento",
            "manutentores": maintainers,
            "manutentor": maintainers[0] if maintainers else "",
            "numero_manutentores": len(maintainers),
            "data_inicio": record.get("data_inicio") or started_date,
            "hora_inicio": record.get("hora_inicio") or started_time,
            "atualizada_em": started_at.isoformat(timespec="seconds"),
        })
        record.setdefault("eventos", []).append({
            "tipo": "retomada" if is_resumption else "inicio_atendimento",
            "em": started_at.isoformat(timespec="seconds"),
            "manutentor": maintainer,
            "turno": session["turno_inicio"],
            "observacao": session["observacao_inicio"],
        })
        record["tempos"] = _order_times(record)
        _write_database(path, records)
    return record


def handoff_order(order_id: str, payload: dict, actor: dict | None = None) -> dict:
    authenticated = _authenticate_action(payload, "handoff_os", actor)
    maintainer = authenticated["nome"]
    supervisor_override = authenticated.get("nivel") in {"gestor", "supervisor"}
    notes = str(payload.get("observacao", "")).strip()
    next_shift = str(payload.get("proximo_turno", "")).strip()
    if not notes:
        raise ValueError("Descreva o que foi feito e o que falta para o próximo turno.")
    configured_shifts = _read_configuration().get("turnos", [])
    matching_shift = next((shift for shift in configured_shifts if str(shift.get("id")) == next_shift), None)
    if matching_shift is None:
        matching_shift = next((shift for shift in configured_shifts if shift.get("nome", "").casefold() == next_shift.casefold()), None)
    if matching_shift is None:
        raise ValueError("Selecione o próximo turno responsável.")
    next_shift = matching_shift["nome"]

    with WRITE_LOCK:
        path, records, index = _find_record(order_id)
        record = records[index]
        if record["status"] == "fechada":
            raise ValueError("Uma OS encerrada não pode ser passada para outro turno.")
        sessions = _ensure_attendances(record)
        session = next((item for item in reversed(sessions) if item.get("manutentor", "").upper() == maintainer.upper() and item.get("status") == "em_andamento"), None)
        if session is None and not supervisor_override:
            raise PermissionError("Não existe atendimento ativo seu nesta OS.")
        handed_off_at = datetime.now().astimezone()
        if session:
            session.update(
                status="passado",
                data_fim=handed_off_at.date().isoformat(),
                hora_fim=handed_off_at.strftime("%H:%M"),
                proximo_turno=next_shift,
                observacao_passagem=notes[:3000],
            )
        elif supervisor_override:
            for active_session in sessions:
                if active_session.get("status") == "em_andamento":
                    active_session.update(
                        status="passado_supervisao",
                        data_fim=handed_off_at.date().isoformat(),
                        hora_fim=handed_off_at.strftime("%H:%M"),
                        proximo_turno=next_shift,
                        observacao_passagem=notes[:3000],
                    )
        still_active = any(item.get("status") == "em_andamento" for item in sessions)
        record.update(
            status="em_andamento" if still_active else "aguardando_retomada",
            proximo_turno=next_shift,
            atualizada_em=handed_off_at.isoformat(timespec="seconds"),
        )
        record.setdefault("eventos", []).append({
            "tipo": "passagem_turno",
            "em": handed_off_at.isoformat(timespec="seconds"),
            "manutentor": maintainer,
            "nivel_responsavel": authenticated.get("nivel"),
            "proximo_turno": next_shift,
            "observacao": notes[:3000],
        })
        record["tempos"] = _order_times(record)
        _write_database(path, records)
    return record


def close_order(order_id: str, payload: dict, actor: dict | None = None) -> dict:
    authenticated = _authenticate_action(payload, "close_os", actor)
    maintainer = authenticated["nome"]
    is_oversight_close = authenticated.get("nivel") in {"gestor", "supervisor"}
    action = str(payload.get("atuacao", "")).strip()
    if not action:
        raise ValueError("Descreva a atuação realizada antes de dar baixa.")
    closing_images = _prepare_order_images(payload.get("imagens_fechamento"), "baixa")

    with WRITE_LOCK:
        path, records, index = _find_record(order_id)
        record = records[index]
        if record["status"] != "em_andamento":
            raise ValueError("Assuma a OS antes de dar baixa.")
        sessions = _ensure_attendances(record)
        session = next((item for item in reversed(sessions) if item.get("manutentor", "").upper() == maintainer.upper() and item.get("status") == "em_andamento"), None)
        if session is None and not is_oversight_close:
            raise PermissionError("Para dar baixa, assuma esta OS com seu PIN individual.")
        other_active_sessions = [item for item in sessions if item is not session and item.get("status") == "em_andamento"]
        if other_active_sessions and not is_oversight_close:
            raise ValueError("Outro manutentor ainda está ativo nesta OS. Encerre ou passe o turno dele antes da baixa final.")
        closed_at = datetime.now().astimezone()
        if session:
            session.update(
                status="concluido",
                data_fim=closed_at.date().isoformat(),
                hora_fim=closed_at.strftime("%H:%M"),
                atuacao=action[:4000],
                observacao_fechamento=str(payload.get("observacao", "")).strip()[:2000],
            )
        elif is_oversight_close:
            for active_session in other_active_sessions:
                active_session.update(
                    status="encerrado_supervisao",
                    data_fim=closed_at.date().isoformat(),
                    hora_fim=closed_at.strftime("%H:%M"),
                    observacao_fechamento=str(payload.get("observacao", "")).strip()[:2000],
                )
        maintainers = list(dict.fromkeys(
            item["manutentor"] for item in sessions
            if item.get("manutentor") and item.get("atendimento_tecnico", True)
        ))
        completed = {
            **record,
            "status": "fechada",
            "manutentores": maintainers,
            "manutentor": maintainers[0] if maintainers else maintainer,
            "numero_manutentores": len(maintainers),
            "data_fechamento": closed_at.date().isoformat(),
            "hora_fechamento": closed_at.strftime("%H:%M"),
            "atuacao": "\n".join(item.get("atuacao", "") for item in sessions if item.get("atuacao")) or action[:4000],
            "acao_preventiva": str(payload.get("acao_preventiva", "Não")).strip(),
            "observacao_fechamento": str(payload.get("observacao", "")).strip()[:2000],
            "imagens_fechamento": [],
            "atualizada_em": closed_at.isoformat(timespec="seconds"),
        }
        completed.setdefault("eventos", []).append({
            "tipo": "baixa",
            "em": closed_at.isoformat(timespec="seconds"),
            "manutentor": maintainer,
            "nivel_responsavel": authenticated.get("nivel"),
            "atuacao": action[:4000],
            "observacao": completed["observacao_fechamento"],
        })
        completed["tempos"] = _order_times(completed)
        saved_image_files = []
        archive_image_files = []
        original_image_files = []
        report_path = None
        report_created = False
        report_preexisting = False
        archive_written = False
        committed = False
        try:
            completed["imagens_fechamento"], saved_image_files = _save_order_images(
                closing_images,
                int(record.get("numero", 0)),
                record["data_abertura"],
                "baixa",
            )
            closing_month = closed_at.strftime("%Y-%m")
            closing_path = _database_path(DATA_ROOT, "OS Executadas", closing_month, "Executadas")
            completed, archive_image_files, original_image_files = _copy_order_images_to_archive(completed, closing_path.parent)
            report_name = f"OS_{int(record.get('numero', 0)):02d}_{closed_at.date().isoformat()}.pdf"
            report_path = closing_path.parent / report_name
            report_preexisting = report_path.exists()
            completed["relatorio_pdf"] = report_path.relative_to(DATA_ROOT).as_posix()
            _create_order_report_pdf(completed, report_path)
            report_created = True
            closing_records = _read_database(closing_path)
            closing_records = [item for item in closing_records if item.get("id") != order_id]
            closing_records.append(completed)
            _write_database(closing_path, closing_records)
            archive_written = True
            records.pop(index)
            _write_database(path, records)
            committed = True
        finally:
            if not committed and not archive_written:
                _remove_files(saved_image_files)
                _remove_files(archive_image_files)
                if report_created and not report_preexisting and report_path is not None:
                    report_path.unlink(missing_ok=True)
        failures = _remove_archived_originals(original_image_files)
        if failures:
            completed["aviso_arquivamento"] = "OS arquivada, mas não foi possível remover imagens antigas: " + ", ".join(failures)
    return completed


def create_preventive(payload: dict, actor: dict | None = None) -> dict:
    if actor is not None:
        require_permission(actor, "schedule_preventives")
    activity = str(payload.get("atividade", "")).strip()
    maintainers = payload.get("executores", [])
    if not activity:
        raise ValueError("Informe o nome da preventiva ou atividade programada.")
    if not isinstance(maintainers, list):
        maintainers = [maintainers]
    maintainers = [str(name).strip() for name in maintainers if str(name).strip()]
    if not maintainers:
        raise ValueError("Selecione ao menos um manutentor executor.")
    if len(maintainers) > 6:
        raise ValueError("A planilha-base permite até seis executores por preventiva.")

    start_date = str(payload.get("data_inicio", "")).strip()
    end_date = str(payload.get("data_fim", "")).strip()
    start_time = str(payload.get("hora_inicio", "")).strip()
    end_time = str(payload.get("hora_fim", "")).strip()
    start = _timestamp_for_storage(start_date, start_time)
    end = _timestamp_for_storage(end_date, end_time)
    if start is None or end is None or end <= start:
        raise ValueError("Informe uma data e hora de término posteriores ao início.")
    if start.strftime("%Y-%m") != end.strftime("%Y-%m"):
        raise ValueError("Para preventiva que cruza mês, registre uma linha em cada mês, conforme a planilha-base.")
    try:
        break_hours = float(payload.get("desconto_intervalo_horas", 0) or 0)
    except (TypeError, ValueError) as error:
        raise ValueError("O desconto de intervalo deve ser numérico.") from error
    duration = (end - start).total_seconds() / 3600
    if break_hours < 0 or break_hours > duration:
        raise ValueError("O desconto de intervalo não pode superar a duração da preventiva.")

    year_month = start.strftime("%Y-%m")
    with WRITE_LOCK:
        path = _database_path(DATA_ROOT, "Preventivas Programadas", year_month, "Preventivas")
        records = _read_database(path)
        sequence = max((int(item.get("numero", 0)) for item in _all_preventive_records()), default=0) + 1
        now = datetime.now().astimezone()
        preventive = {
            "id": f"PV {sequence:03d}",
            "numero": sequence,
            "status": "programada",
            "mes": year_month,
            "atividade": activity[:180],
            "maquina_area": str(payload.get("maquina_area", "")).strip()[:180],
            "data_inicio": start.date().isoformat(),
            "hora_inicio": start.strftime("%H:%M"),
            "data_fim": end.date().isoformat(),
            "hora_fim": end.strftime("%H:%M"),
            "executores": maintainers[:6],
            "programada_por": actor.get("nome") if actor else "",
            "desconto_intervalo_horas": break_hours,
            "observacao": str(payload.get("observacao", "")).strip()[:2000],
            "criada_em": now.isoformat(timespec="seconds"),
            "eventos": [{"tipo": "programada", "em": now.isoformat(timespec="seconds")}],
        }
        records.append(preventive)
        _write_database(path, records)
    return preventive


def _timestamp_for_storage(date_value: str, time_value: str) -> datetime | None:
    try:
        return datetime.strptime(f"{date_value} {time_value}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def _backup_inventory() -> list[dict]:
    root = DATA_ROOT / "Backups"
    if not root.exists():
        return []
    return sorted((
        {
            "arquivo": str(path.relative_to(DATA_ROOT)),
            "bytes": path.stat().st_size,
            "modificado_em": datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
        }
        for path in root.rglob("*") if path.is_file()
    ), key=lambda item: item["modificado_em"], reverse=True)


def _orders_csv() -> bytes:
    output = io.StringIO(newline="")
    columns = [
        "id", "status", "data_abertura", "hora_abertura", "turno_abertura", "maquina", "parada",
        "tipo_manutencao", "natureza_manutencao", "prioridade", "componente", "sintomas", "solicitante", "manutentores",
        "data_inicio", "hora_inicio", "data_fechamento", "hora_fechamento", "espera_inicial_min", "espera_entre_turnos_min",
        "atuacao_min", "total_min", "atuacao", "acao_preventiva",
        "observacao_abertura", "observacao_fechamento", "proximo_turno", "atendimentos", "eventos",
    ]
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for order in list_orders():
        row = dict(order)
        for key in ("espera_inicial_min", "espera_entre_turnos_min", "atuacao_min", "total_min"):
            row[key] = (order.get("tempos") or {}).get(key)
        row["manutentores"] = "; ".join(row.get("manutentores", []))
        row["atendimentos"] = " | ".join(
            f"{item.get('manutentor', '')}: {item.get('data_inicio', '')} {item.get('hora_inicio', '')}"
            f"-{item.get('data_fim') or 'em andamento'} {item.get('hora_fim') or ''}"
            f" [{item.get('status', '')}] turno={item.get('turno_inicio', '')}"
            f" passagem={item.get('observacao_passagem', '')} atuação={item.get('atuacao', '')}"
            for item in order.get("atendimentos", [])
        )
        row["eventos"] = " | ".join(
            f"{item.get('em', '')} {item.get('tipo', '')} {item.get('manutentor', '')}: {item.get('observacao', '')}"
            for item in order.get("eventos", [])
        )
        writer.writerow(row)
    return ("\ufeff" + output.getvalue()).encode("utf-8")


class AppHandler(BaseHTTPRequestHandler):
    server_version = "ManutencaoOS/1.0"

    def _send_json(self, status: int, data: object) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Tamanho da requisição inválido.") from error
        if length < 1 or length > MAX_REQUEST_BODY_BYTES:
            raise ValueError("A requisição excede o limite permitido de 40 MB.")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("O conteúdo enviado não é um JSON válido.") from error
        if not isinstance(payload, dict):
            raise ValueError("O conteúdo enviado não é válido.")
        return payload

    def _current_profile(self) -> dict | None:
        authorization = self.headers.get("Authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.casefold() != "bearer":
            return None
        return session_profile(token.strip())

    def _profile_for(self, *permissions: str) -> dict | None:
        profile = self._current_profile()
        if profile is None:
            self._send_json(401, {"erro": "Entre com seu perfil para continuar."})
            return None
        if not any(has_permission(profile, permission) for permission in permissions):
            self._send_json(403, {"erro": "Seu nível de acesso não permite visualizar esta área."})
            return None
        return profile

    def _order_consultation_profile(self) -> dict | None:
        profile = self._current_profile()
        if profile is None:
            self._send_json(401, {"erro": "Entre com seu perfil para consultar as ordens."})
            return None
        if profile.get("nivel") not in {"gestor", "supervisor", "manutentor"}:
            self._send_json(403, {"erro": "Seu perfil não pode consultar ordens de serviço."})
            return None
        return profile

    def _send_binary(self, content: bytes, content_type: str, filename: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Content-Disposition", f'inline; filename="{filename}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        parsed_url = urlsplit(self.path)
        route = parsed_url.path
        if route == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if route == "/ready":
            if self._profile_for("view_management") is None:
                return
            try:
                _check_storage_readable()
            except (OSError, ValueError, UnicodeError) as error:
                print(f"Verificação de armazenamento falhou: {type(error).__name__}")
                self._send_json(503, {"status": "indisponivel", "verificacao": "leitura"})
                return
            self._send_json(200, {"status": "disponivel", "verificacao": "leitura"})
            return
        if route == "/api/auth/options":
            status = auth_status()
            self._send_json(200, {
                "bootstrap_required": status["requer_token_bootstrap"],
            })
            return
        if route.startswith("/api/") and self._current_profile() is None:
            self._send_json(401, {"erro": "Entre com seu perfil para continuar."})
            return
        if route == "/api/auth/status":
            profile = self._profile_for("view_management", "register_people", "manage_profiles", "delete_profiles")
            if profile is not None:
                self._send_json(200, auth_status())
            return
        if route == "/api/auth/me":
            profile = self._current_profile()
            if profile is None:
                self._send_json(401, {"erro": "Sessão expirada ou não autenticada."})
                return
            self._send_json(200, _profile_public(profile))
            return
        if route == "/api/auth/profiles":
            if self._profile_for("view_management") is None:
                return
            self._send_json(200, auth_status()["perfis"])
            return
        if route == "/api/options/os":
            profile = self._current_profile()
            config = _read_configuration()
            options = {
                "maquinas_no_indicador": config.get("maquinas_no_indicador", []),
                "maquinas_fora_indicador": config.get("maquinas_fora_indicador", []),
            }
            if profile and has_permission(profile, "view_queue"):
                options["turnos"] = [
                    {"id": shift.get("id"), "nome": shift.get("nome")}
                    for shift in config.get("turnos", [])
                ]
            if profile and has_permission(profile, "schedule_preventives"):
                options["manutentores"] = config.get("manutentores", [])
            self._send_json(200, options)
            return
        if route == "/api/orders/public-open":
            if self._profile_for("view_queue", "view_history", "open_os") is None:
                return
            self._send_json(200, list_public_open_orders())
            return
        if route == "/api/orders/lookup":
            profile = self._order_consultation_profile()
            if profile is None:
                return
            query = parse_qs(parsed_url.query).get("query", [""])[0].strip().casefold()
            if not query or len(query) > 160:
                self._send_json(400, {"erro": "Informe o número da OS, a máquina ou um termo para pesquisar."})
                return
            matches = []
            number_match = re.fullmatch(r"(?:os\s*)?([0-9]+)", query)
            for order in list_orders():
                searchable = [
                    order.get("id", ""),
                    order.get("maquina", ""),
                    order.get("solicitante", ""),
                    order.get("sintomas", ""),
                    order.get("atuacao", ""),
                    *(order.get("manutentores") or []),
                ]
                matches_number = number_match is not None and int(order.get("numero", 0)) == int(number_match.group(1))
                if matches_number or (number_match is None and any(query in str(value).casefold() for value in searchable)):
                    matches.append(_order_lookup_result(order))
                    if len(matches) == 50:
                        break
            self._send_json(200, matches)
            return
        image_match = re.fullmatch(r"/api/orders/([^/]+)/images/(abertura|baixa)/([1-9][0-9]{0,3})", route)
        if image_match:
            if self._order_consultation_profile() is None:
                return
            order_id = unquote(image_match.group(1))
            key = "imagens_abertura" if image_match.group(2) == "abertura" else "imagens_fechamento"
            try:
                _, records, index = _find_record(order_id)
            except KeyError:
                self._send_json(404, {"erro": "OS não encontrada."})
                return
            attachments = records[index].get(key) or []
            image_index = int(image_match.group(3)) - 1
            if image_index >= len(attachments):
                self._send_json(404, {"erro": "Imagem não encontrada."})
                return
            try:
                image_path = _resolve_data_file(attachments[image_index].get("arquivo"))
                image = image_path.read_bytes()
            except (OSError, ValueError):
                self._send_json(404, {"erro": "Imagem não encontrada."})
                return
            self._send_binary(image, "image/jpeg", image_path.name)
            return
        report_match = re.fullmatch(r"/api/orders/([^/]+)/report\.pdf", route)
        if report_match:
            if self._order_consultation_profile() is None:
                return
            order_id = unquote(report_match.group(1))
            try:
                with WRITE_LOCK:
                    _, records, index = _find_record(order_id)
                    record = records[index]
                    with tempfile.TemporaryDirectory(prefix="relatorio-os-") as directory:
                        report_path = Path(directory) / "relatorio.pdf"
                        _create_order_report_pdf(record, report_path)
                        report = report_path.read_bytes()
            except KeyError:
                self._send_json(404, {"erro": "OS não encontrada."})
                return
            except (ReportGenerationError, OSError, ValueError) as error:
                print(f"Falha ao gerar relatório da OS {order_id}: {error}")
                self._send_json(500, {"erro": "Não foi possível gerar o relatório PDF da OS. Verifique os anexos e o armazenamento."})
                return
            self._send_binary(report, "application/pdf", f"OS_{int(record.get('numero', 0)):02d}.pdf")
            return
        if route == "/api/orders":
            profile = self._profile_for("view_history", "view_queue", "open_os")
            if profile is None:
                return
            initialize_storage()
            orders = list_orders()
            if has_permission(profile, "view_history"):
                visible_orders = orders
            elif has_permission(profile, "view_queue"):
                visible_orders = [order for order in orders if order.get("status") != "fechada"]
            else:
                visible_orders = []
            self._send_json(200, visible_orders)
            return
        if route == "/api/preventives":
            profile = self._profile_for("view_indicators", "schedule_preventives")
            if profile is None:
                return
            if profile.get("nivel") == "manutentor" and not has_permission(profile, "schedule_preventives"):
                self._send_json(403, {"erro": "Seu nível de acesso não permite visualizar esta área."})
                return
            initialize_storage()
            self._send_json(200, _all_preventive_records())
            return
        if route == "/api/config":
            profile = self._profile_for("view_management", "view_indicators")
            if profile is None:
                return
            if profile.get("nivel") == "manutentor" and not has_permission(profile, "view_management"):
                self._send_json(403, {"erro": "Seu nível de acesso não permite visualizar esta área."})
                return
            self._send_json(200, _read_configuration())
            return
        if route == "/api/backups":
            if self._profile_for("view_backups") is None:
                return
            self._send_json(200, _backup_inventory())
            return
        if route == "/api/analysis":
            profile = self._current_profile()
            if profile is None:
                self._send_json(401, {"erro": "Entre com seu perfil para continuar."})
                return
            if profile.get("nivel") != "manutentor" and not has_permission(profile, "view_indicators"):
                self._send_json(403, {"erro": "Seu nível de acesso não permite visualizar esta área."})
                return
            initialize_storage()
            parameters = parse_qs(parsed_url.query)
            config = _read_configuration()
            try:
                year = int(parameters.get("year", [str(config["ano_referencia"])])[0])
                month_text = parameters.get("month", [""])[0]
                month = int(month_text) if month_text else None
                if month is not None and not 1 <= month <= 12:
                    raise ValueError("O mês precisa estar entre 1 e 12.")
            except (TypeError, ValueError) as error:
                self._send_json(400, {"erro": str(error) or "Período inválido."})
                return
            with WRITE_LOCK:
                analysis = calculate_kpis(_all_order_records(), _all_preventive_records(), config, year, month)
            if profile.get("nivel") == "manutentor":
                name = normalize_profile_name(profile["nome"])
                def own_worker(items: list[dict]) -> dict | None:
                    return next((item for item in items if normalize_profile_name(item.get("nome")) == name), None)
                analysis = {
                    "ano": analysis["ano"],
                    "mes": analysis["mes"],
                    "meta_indice_parada": analysis["meta_indice_parada"],
                    "individual": own_worker(analysis["manutentores"]["resumo"]),
                    "individual_anual": own_worker(analysis["ano_completo"]["manutentores"]["resumo"]),
                    "equipe": {"utilizacao": analysis["resumo"]["utilizacao_equipe"], "os": analysis["resumo"]["os_no_periodo"], "encerradas": analysis["resumo"]["os_encerradas_no_periodo"]},
                    "equipe_anual": {"utilizacao": analysis["ano_completo"]["utilizacao_equipe"], "os": analysis["ano_completo"]["os"], "encerradas": analysis["ano_completo"]["encerradas"]},
                    "evolucao_mensal": [
                        {key: item[key] for key in ("mes", "indice_parada", "meta", "os", "encerradas", "chegada_media_horas", "atuacao_media_horas", "espera_turno_media_horas", "tempo_total_medio_horas")}
                        for item in analysis["evolucao_mensal"]
                    ],
                }
            self._send_json(200, analysis)
            return
        if route == "/api/export/orders.csv":
            if self._profile_for("view_history") is None:
                return
            body = _orders_csv()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", "attachment; filename=historico-os.csv")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if route == "/":
            file_path = WEB_ROOT / "index.html"
        elif route in {"/app.js", "/styles.css", "/manifest.webmanifest", "/service-worker.js", "/offline.html"}:
            file_path = WEB_ROOT / route.lstrip("/")
        elif route.startswith("/assets/"):
            file_path = (WEB_ROOT / route.lstrip("/")).resolve()
            if WEB_ROOT.resolve() not in file_path.parents:
                self._send_json(404, {"erro": "Arquivo não encontrado."})
                return
        else:
            self._send_json(404, {"erro": "Página não encontrada."})
            return
        try:
            body = file_path.read_bytes()
        except OSError:
            self._send_json(500, {"erro": "Arquivos da interface não foram encontrados."})
            return
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".png": "image/png",
            ".webmanifest": "application/manifest+json; charset=utf-8",
        }.get(file_path.suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        route = urlsplit(self.path).path
        try:
            payload = self._read_json()
            fetch_site = self.headers.get("Sec-Fetch-Site", "").casefold()
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "").casefold()
            if fetch_site == "cross-site" or (origin and urlsplit(origin).netloc.casefold() != host):
                self._send_json(403, {"erro": "Requisição de outra origem recusada."})
                return
            if route == "/api/auth/login":
                self._send_json(200, login_profile(payload.get("nome", ""), payload.get("pin", "")))
                return
            if route == "/api/auth/worker-login":
                self._send_json(200, login_worker_code(payload.get("codigo", "")))
                return
            if route == "/api/auth/management/bootstrap":
                self._send_json(201, bootstrap_management_pin(payload))
                return
            if self._current_profile() is None:
                self._send_json(401, {"erro": "Entre com seu perfil para continuar."})
                return
            if route == "/api/auth/logout":
                token = self.headers.get("Authorization", "").partition(" ")[2].strip()
                if token:
                    ACTIVE_SESSIONS.pop(token, None)
                self._send_json(200, {"ok": True})
                return
            action_match = re.fullmatch(r"/api/orders/([^/]+)/(start|handoff|close|delete)", route)
            protected_mutation = route in {
                "/api/orders", "/api/preventives", "/api/auth/profiles",
                "/api/auth/profiles/update", "/api/auth/profiles/delete",
            } or action_match is not None
            profile = self._current_profile() if protected_mutation else None
            if profile and not (action_match and action_match.group(2) != "delete" and profile.get("nivel") == "manutentor"):
                authenticate_profile(profile["nome"], payload.get("confirmacao_credencial", ""))
            if route == "/api/orders":
                require_permission(profile, "open_os")
                self._send_json(201, create_order(payload, profile))
                return
            if route == "/api/preventives":
                profile = self._profile_for("schedule_preventives")
                if profile is None:
                    return
                self._send_json(201, create_preventive(payload, profile))
                return
            if route == "/api/auth/profiles":
                profile = self._profile_for("register_people")
                if profile is None:
                    return
                self._send_json(201, register_profile(payload, profile))
                return
            if route == "/api/auth/profiles/update":
                profile = self._profile_for("manage_profiles")
                if profile is None:
                    return
                self._send_json(200, update_profile(payload.get("profile_name", ""), payload, profile))
                return
            if route == "/api/auth/profiles/delete":
                profile = self._profile_for("delete_profiles")
                if profile is None:
                    return
                self._send_json(200, delete_profile(payload.get("profile_name", ""), profile))
                return
            match = action_match
            if match:
                order_id, action = unquote(match.group(1)), match.group(2)
                if action == "delete":
                    if profile is None:
                        self._send_json(401, {"erro": "Entre com seu perfil para continuar."})
                        return
                    self._send_json(200, delete_order(order_id, profile))
                    return
                permission = {"start": "assume_os", "handoff": "handoff_os", "close": "close_os"}[action]
                profile = self._profile_for(permission)
                if profile is None:
                    return
                result = {
                    "start": start_order,
                    "handoff": handoff_order,
                    "close": close_order,
                }[action](order_id, payload, profile)
                if profile.get("nivel") == "manutentor":
                    token = self.headers.get("Authorization", "").partition(" ")[2].strip()
                    if token:
                        ACTIVE_SESSIONS.pop(token, None)
                self._send_json(200, result)
                return
            self._send_json(404, {"erro": "Operação não encontrada."})
        except PermissionError as error:
            self._send_json(403, {"erro": str(error)})
        except KeyError as error:
            self._send_json(404, {"erro": str(error).strip("'")})
        except ValueError as error:
            self._send_json(400, {"erro": str(error)})
        except ReportGenerationError as error:
            print(f"Falha ao gerar relatório da OS: {error}")
            self._send_json(500, {"erro": str(error)})
        except (OSError, json.JSONDecodeError) as error:
            print(f"Falha ao salvar registro: {error}")
            self._send_json(500, {"erro": "Não foi possível gravar os dados e o relatório na pasta do app."})

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        method = self.command if self.command in {"GET", "POST", "HEAD"} else "OUTRO"
        print(f"{self.log_date_time_string()} {method} {code}")

    def log_message(self, format_string: str, *args: object) -> None:
        print(f"{self.log_date_time_string()} Erro no protocolo HTTP.")


def main() -> None:
    if not DATA_ROOT.is_dir():
        raise FileNotFoundError("Diretório de dados indisponível; verifique OS_DATA_DIR e o acesso ao armazenamento.")
    initialize_storage()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), AppHandler)
    try:
        _archive_legacy_completed_orders()
        _archive_deleted_active_orders()
        if _active_manager_count(_profiles_from_store()) == 0:
            print(f"Código único para configurar o PIN da gestão: {BOOTSTRAP_TOKEN}")
        print(f"App de OS disponível em http://127.0.0.1:{PORT}")
        print(f"Arquivos de dados: {DATA_ROOT}")
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando o app...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
