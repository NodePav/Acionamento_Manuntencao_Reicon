import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
from matplotlib.backends.backend_agg import FigureCanvasAgg
from PIL import Image


class OrderWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_data_root = app.DATA_ROOT
        self.original_bootstrap_used = app.BOOTSTRAP_TOKEN_USED
        app.DATA_ROOT = Path(self.temp_dir.name)
        app.BOOTSTRAP_TOKEN_USED = False
        app.FAILED_PIN_ATTEMPTS.clear()
        app.initialize_storage()
        app.bootstrap_management_pin({
            "setup_token": app.BOOTSTRAP_TOKEN,
            "nome": "GESTOR TESTE",
            "pin": "739154",
            "confirmacao_pin": "739154",
        })
        manager = app.authenticate_profile("GESTOR TESTE", "739154")
        self.manager = manager
        app.register_profile({
            "nome": "DANIEL",
            "nivel": "manutentor",
            "pin": "482915",
            "confirmacao_pin": "482915",
        }, manager)
        app.register_profile({
            "nome": "FELIPE",
            "nivel": "manutentor",
            "pin": "617304",
            "confirmacao_pin": "617304",
        }, manager)
        self.order = app.create_order({"maquina": "TREFILA 08 FIOS", "sintomas": "Falha de teste", "solicitante": "Solicitante", "natureza_manutencao": "Elétrica"})

    def tearDown(self):
        app.DATA_ROOT = self.original_data_root
        app.BOOTSTRAP_TOKEN_USED = self.original_bootstrap_used
        app.FAILED_PIN_ATTEMPTS.clear()
        self.temp_dir.cleanup()

    @staticmethod
    def png_upload(name):
        image_buffer = BytesIO()
        Image.new("RGB", (4, 4), "red").save(image_buffer, format="PNG")
        encoded = base64.b64encode(image_buffer.getvalue()).decode("ascii")
        return {"nome": name, "data_url": f"data:image/png;base64,{encoded}"}

    def test_mechanical_area_is_preserved_in_public_list_and_export(self):
        order = app.create_order({"maquina": "BOMBA", "sintomas": "Falha", "solicitante": "Pessoa", "natureza_manutencao": "mecanica"})
        self.assertEqual(order["natureza_manutencao"], "Mecânica")
        public = next(item for item in app.list_public_open_orders() if item["id"] == order["id"])
        self.assertEqual(public["natureza_manutencao"], "Mecânica")
        self.assertIn("natureza_manutencao", app._orders_csv().decode("utf-8-sig"))

    def test_simultaneous_order_creation_in_one_process_preserves_records(self):
        def create(index):
            return app.create_order({
                "maquina": f"MAQUINA {index}", "sintomas": "Falha", "solicitante": "Solicitante",
                "natureza_manutencao": "Mecânica",
            })

        with ThreadPoolExecutor(max_workers=8) as executor:
            created = list(executor.map(create, range(12)))
        self.assertEqual(len({order["numero"] for order in created}), 12)
        existing_ids = {order["id"] for order in app.list_orders()}
        self.assertTrue({order["id"] for order in created}.issubset(existing_ids))

    def test_offline_copy_restores_order_and_image_in_separate_directory(self):
        order = app.create_order({
            "maquina": "BOMBA", "sintomas": "Falha", "solicitante": "Solicitante",
            "natureza_manutencao": "Mecânica", "imagens_abertura": [self.png_upload("problema.png")],
        })
        source = app.DATA_ROOT
        image = Path(order["imagens_abertura"][0]["arquivo"])
        original_digest = hashlib.sha256((source / image).read_bytes()).digest()
        with tempfile.TemporaryDirectory() as directory:
            restored = Path(directory) / "restauracao"
            shutil.copytree(source, restored)
            app.DATA_ROOT = restored
            try:
                recovered = next(item for item in app.list_orders() if item["id"] == order["id"])
                self.assertEqual(recovered["maquina"], order["maquina"])
                self.assertEqual(hashlib.sha256((restored / image).read_bytes()).digest(), original_digest)
            finally:
                app.DATA_ROOT = source

    def test_images_are_saved_and_closing_generates_numbered_pdf(self):
        order = app.create_order({
            "maquina": "BOMBA",
            "sintomas": "Vazamento identificado",
            "solicitante": "Solicitante",
            "natureza_manutencao": "Mecânica",
            "imagens_abertura": [self.png_upload("problema.png")],
        })
        opening_image = app.DATA_ROOT / order["imagens_abertura"][0]["arquivo"]
        self.assertTrue(opening_image.is_file())
        self.assertEqual(order["imagens_abertura"][0]["nome"], "problema.png")

        app.start_order(order["id"], {}, self.manager)
        closed = app.close_order(order["id"], {
            "atuacao": "Vazamento corrigido e equipamento testado",
            "imagens_fechamento": [self.png_upload("servico.png")],
        }, self.manager)

        closing_image = app.DATA_ROOT / closed["imagens_fechamento"][0]["arquivo"]
        archived_opening_image = app.DATA_ROOT / closed["imagens_abertura"][0]["arquivo"]
        report = app.DATA_ROOT / closed["relatorio_pdf"]
        self.assertTrue(closing_image.is_file())
        self.assertTrue(archived_opening_image.is_file())
        self.assertFalse(opening_image.exists())
        self.assertTrue(archived_opening_image.is_relative_to(app.DATA_ROOT / "OS Executadas"))
        self.assertNotIn(order["id"], [item["id"] for item in app._all_open_records()])
        self.assertEqual(next(item for item in app.list_orders() if item["id"] == order["id"])["status"], "fechada")
        self.assertEqual(report.name, f"OS_{order['numero']:02d}_{closed['data_fechamento']}.pdf")
        self.assertTrue(report.is_file())
        self.assertTrue(report.read_bytes().startswith(b"%PDF"))
        lookup_result = app._order_lookup_result(closed)
        self.assertTrue(lookup_result["tem_relatorio_pdf"])
        self.assertNotIn("relatorio_pdf", lookup_result)

    def test_rejects_corrupted_order_image(self):
        with self.assertRaisesRegex(ValueError, "não pôde ser lida"):
            app.create_order({
                "maquina": "BOMBA",
                "sintomas": "Falha",
                "solicitante": "Solicitante",
                "natureza_manutencao": "Mecânica",
                "imagens_abertura": [{"nome": "invalida.png", "data_url": "data:image/png;base64,YmFk"}],
            })

    def test_phone_image_orientation_is_preserved(self):
        image_buffer = BytesIO()
        image = Image.new("RGB", (4, 2), "red")
        exif = image.getexif()
        exif[274] = 6
        image.save(image_buffer, format="JPEG", exif=exif)
        encoded = base64.b64encode(image_buffer.getvalue()).decode("ascii")
        prepared = app._prepare_order_images([{"nome": "foto.jpg", "data_url": f"data:image/jpeg;base64,{encoded}"}], "abertura")
        with Image.open(BytesIO(prepared[0][1])) as normalized:
            self.assertEqual(normalized.size, (2, 4))

    def test_legacy_closed_order_moves_complete_record_and_images_to_archive(self):
        order = app.create_order({
            "maquina": "BOMBA", "sintomas": "Vazamento", "solicitante": "Solicitante",
            "natureza_manutencao": "Mecânica", "imagens_abertura": [self.png_upload("problema.png")],
        })
        active_path, records, index = app._find_record(order["id"])
        image_path = app.DATA_ROOT / order["imagens_abertura"][0]["arquivo"]
        record = records[index]
        record.update(status="fechada", data_fechamento=record["data_abertura"], atuacao="Reparado")
        app._write_database(active_path, records)
        archive_path = app._database_path(app.DATA_ROOT, "OS Executadas", record["mes_abertura"], "Executadas")
        app._write_database(archive_path, [{**record, "imagens_abertura": []}])

        app._archive_legacy_completed_orders()
        archived = next(item for item in app.list_orders() if item["id"] == order["id"])
        self.assertNotIn(order["id"], [item["id"] for item in app._all_open_records()])
        self.assertEqual(archived["imagens_abertura"][0]["nome"], "problema.png")
        self.assertTrue((app.DATA_ROOT / archived["imagens_abertura"][0]["arquivo"]).exists())
        self.assertTrue((app.DATA_ROOT / archived["relatorio_pdf"]).exists())
        self.assertFalse(image_path.exists())
        self.assertTrue(list((app.DATA_ROOT / "Backups" / "Registros OS").rglob("*.json")))
        app._archive_legacy_completed_orders()
        self.assertEqual(sum(item["id"] == order["id"] for item in app.list_orders()), 1)

    def test_archive_survives_failure_removing_active_record_and_recovers(self):
        order = app.create_order({
            "maquina": "BOMBA", "sintomas": "Falha", "solicitante": "Solicitante",
            "natureza_manutencao": "Mecânica", "imagens_abertura": [self.png_upload("problema.png")],
        })
        app.start_order(order["id"], {}, self.manager)
        active_path = app._open_database_path(order)
        write_database = app._write_database

        def fail_active_write(path, records):
            if path == active_path:
                raise OSError("Falha simulada")
            return write_database(path, records)

        with patch.object(app, "_write_database", side_effect=fail_active_write):
            with self.assertRaisesRegex(OSError, "Falha simulada"):
                app.close_order(order["id"], {"atuacao": "Reparado", "imagens_fechamento": [self.png_upload("servico.png")]}, self.manager)
        archived = next(item for item in app.list_orders() if item["id"] == order["id"])
        self.assertEqual(archived["status"], "fechada")
        self.assertTrue((app.DATA_ROOT / archived["imagens_abertura"][0]["arquivo"]).is_file())
        self.assertTrue((app.DATA_ROOT / archived["relatorio_pdf"]).is_file())
        app._archive_legacy_completed_orders()
        self.assertNotIn(order["id"], [item["id"] for item in app._all_open_records()])
        self.assertEqual(next(item for item in app.list_orders() if item["id"] == order["id"])["status"], "fechada")
        self.assertFalse(list(active_path.parent.rglob(f"OS_{order['numero']:02d}_baixa_*.jpg")))

    def test_legacy_migration_preserves_distinct_images_with_colliding_names(self):
        order = app.create_order({
            "maquina": "BOMBA", "sintomas": "Falha", "solicitante": "Solicitante",
            "natureza_manutencao": "Mecânica", "imagens_abertura": [self.png_upload("original.png")],
        })
        active_path, records, index = app._find_record(order["id"])
        record = records[index]
        record.update(status="fechada", data_fechamento=record["data_abertura"], atuacao="Reparado")
        app._write_database(active_path, records)
        archive_path = app._database_path(app.DATA_ROOT, "OS Executadas", record["mes_abertura"], "Executadas")
        existing_image = archive_path.parent / "Imagens" / f"OS_{order['numero']:02d}_abertura_01.jpg"
        existing_image.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (4, 4), "blue").save(existing_image, format="JPEG")
        existing_bytes = existing_image.read_bytes()
        archived_image = {"nome": "arquivo.png", "arquivo": existing_image.relative_to(app.DATA_ROOT).as_posix()}
        app._write_database(archive_path, [{**record, "imagens_abertura": [archived_image]}])

        app._archive_legacy_completed_orders()
        archived = next(item for item in app.list_orders() if item["id"] == order["id"])
        self.assertEqual([image["nome"] for image in archived["imagens_abertura"]], ["original.png", "arquivo.png"])
        images = [app.DATA_ROOT / image["arquivo"] for image in archived["imagens_abertura"]]
        self.assertTrue(all(path.is_file() for path in images))
        self.assertNotEqual(images[0].read_bytes(), images[1].read_bytes())
        self.assertEqual(existing_image.read_bytes(), existing_bytes)

    def test_report_paginates_long_content_and_numbers_all_pages(self):
        Image.new("RGB", (4, 4), "red").save(app.DATA_ROOT / "test-image.jpg")
        record = {
            "id": "OS 99",
            "status": "fechada",
            "solicitante": "Solicitante de teste",
            "maquina": "Equipamento de teste",
            "manutentores": ["Executor de teste"],
            "sintomas": "W" * 4000,
            "atuacao": "Reparo concluído",
            "eventos": [{"tipo": "baixa", "manutentor": "Responsável de teste", "atuacao": "Reparo concluído"}],
            "imagens_abertura": [{"arquivo": "test-image.jpg", "nome": "W" * 120}],
        }
        rendered = []

        class CapturePdf:
            def __init__(self, path):
                self.path = path

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.path.write_bytes(b"%PDF-test")

            def infodict(self):
                return {}

            def savefig(self, figure):
                rendered.append(figure)

        with patch("matplotlib.backends.backend_pdf.PdfPages", CapturePdf):
            app._create_order_report_pdf(record, app.DATA_ROOT / "relatorio.pdf")
        self.assertGreater(len(rendered), 2)
        for index, figure in enumerate(rendered, start=1):
            texts = [text.get_text() for text in figure.texts]
            self.assertIn(f"Página {index} de {len(rendered)}", texts)
            self.assertEqual(len(figure.axes), 2 if index == len(rendered) else 1)
            canvas = FigureCanvasAgg(figure)
            canvas.draw()
            for text in figure.texts:
                bounds = text.get_window_extent(canvas.get_renderer())
                self.assertGreaterEqual(bounds.x0, 0)
                self.assertLessEqual(bounds.x1, figure.bbox.width)
                self.assertGreaterEqual(bounds.y0, 0)
                self.assertLessEqual(bounds.y1, figure.bbox.height)
        all_text = " ".join(text.get_text() for figure in rendered for text in figure.texts)
        for expected in ("SOLICITANTE", "Solicitante de teste", "EXECUTORES / MANUTENTORES", "Executor de teste", "Responsável de teste", "Reparo concluído"):
            self.assertIn(expected, all_text)
        self.assertEqual(sum(text.get_text().count("W") for figure in rendered for text in figure.texts), 4120)
        self.assertIn("PROBLEMA INFORMADO  |  IMAGEM 1 DE 1", all_text)

    def test_exclusion_preserves_audit_backups_and_numbering(self):
        app.start_order(self.order["id"], {}, self.manager)
        app.close_order(self.order["id"], {"atuacao": "Finalizada"}, self.manager)
        manager = app.register_profile({
            "nome": "GESTOR COMUM",
            "nivel": "gestor",
            "pin": "819274",
            "confirmacao_pin": "819274",
        }, self.manager)
        self.assertEqual(len(app.list_orders()), 1)
        self.assertEqual(app.delete_order(self.order["id"], manager)["excluida"], self.order["id"])
        self.assertEqual(app.list_orders(), [])
        self.assertEqual(app.list_public_open_orders(), [])
        with self.assertRaises(KeyError):
            app._find_record(self.order["id"])
        original = app._all_order_records(include_deleted=True)[0]
        self.assertTrue(original["excluida"])
        self.assertEqual(original["exclusao"]["por"], manager["nome"])
        copy_path = next((app.DATA_ROOT / "OS Executadas").glob("*/*/Executadas_*.json"))
        self.assertTrue(app._read_database(copy_path)[0]["excluida"])
        self.assertTrue(list((app.DATA_ROOT / "Backups" / "Registros OS").rglob("*.json")))
        self.assertTrue(list((app.DATA_ROOT / "Backups" / "OS Executadas").rglob("*.json")))
        next_order = app.create_order({"maquina": "BOMBA", "sintomas": "Falha", "solicitante": "Pessoa", "natureza_manutencao": "Mecânica"})
        self.assertEqual(next_order["numero"], self.order["numero"] + 1)

    def test_any_manager_can_delete_open_and_in_progress_orders(self):
        manager = app.register_profile({
            "nome": "GESTOR COMUM",
            "nivel": "gestor",
            "pin": "819274",
            "confirmacao_pin": "819274",
        }, self.manager)
        open_order = app.create_order({
            "maquina": "BOMBA",
            "sintomas": "Falha de teste",
            "solicitante": "Solicitante",
            "natureza_manutencao": "Mecânica",
        })
        self.assertEqual(app.delete_order(open_order["id"], manager)["excluida"], open_order["id"])
        self.assertNotIn(open_order["id"], [item["id"] for item in app._all_open_records(include_deleted=True)])
        self.assertTrue(any(item["id"] == open_order["id"] and item["excluida"] for item in app._all_order_records(include_deleted=True)))

        in_progress_order = app.create_order({
            "maquina": "BOMBA",
            "sintomas": "Falha em atendimento",
            "solicitante": "Solicitante",
            "natureza_manutencao": "Mecânica",
        })
        app.start_order(in_progress_order["id"], {"manutentor": "DANIEL", "pin": "482915"})
        self.assertEqual(app.delete_order(in_progress_order["id"], manager)["excluida"], in_progress_order["id"])

    def test_handoff_requires_pin_and_preserves_sessions(self):
        with self.assertRaises(PermissionError):
            app.start_order(self.order["id"], {"manutentor": "DANIEL", "pin": "000000"})

        started = app.start_order(self.order["id"], {"manutentor": "DANIEL", "pin": "482915"})
        self.assertEqual(started["atendimentos"][0]["manutentor"], "DANIEL")

        with self.assertRaises(ValueError):
            app.handoff_order(self.order["id"], {
                "manutentor": "DANIEL",
                "pin": "482915",
                "proximo_turno": "2",
                "observacao": "",
            })

        handed_off = app.handoff_order(self.order["id"], {
            "manutentor": "DANIEL",
            "pin": "482915",
            "proximo_turno": "2",
            "observacao": "Componente removido; falta instalar a peça nova.",
        })
        self.assertEqual(handed_off["status"], "aguardando_retomada")
        self.assertEqual(handed_off["atendimentos"][0]["status"], "passado")
        public_order = app.list_public_open_orders()[0]
        self.assertEqual(public_order["manutentores"], ["DANIEL"])
        self.assertEqual(public_order["aguardando_desde"], handed_off["eventos"][-1]["em"])

        resumed = app.start_order(self.order["id"], {
            "manutentor": "FELIPE",
            "pin": "617304",
            "observacao": "Recebido no 2º turno.",
        })
        self.assertEqual(resumed["atendimentos"][1]["manutentor"], "FELIPE")

        closed = app.close_order(self.order["id"], {
            "manutentor": "FELIPE",
            "pin": "617304",
            "atuacao": "Peça instalada e teste realizado.",
        })
        self.assertEqual(closed["status"], "fechada")
        self.assertEqual(app.list_public_open_orders(), [])
        self.assertEqual([event["tipo"] for event in closed["eventos"]], [
            "abertura", "inicio_atendimento", "passagem_turno", "retomada", "baixa",
        ])
        self.assertIn("falta instalar", closed["atendimentos"][0]["observacao_passagem"])

    def test_cannot_close_while_another_maintainer_is_active(self):
        app.start_order(self.order["id"], {"manutentor": "DANIEL", "pin": "482915"})
        app.start_order(self.order["id"], {"manutentor": "FELIPE", "pin": "617304"})

        with self.assertRaisesRegex(ValueError, "Outro manutentor ainda está ativo"):
            app.close_order(self.order["id"], {
                "manutentor": "DANIEL",
                "pin": "482915",
                "atuacao": "Tentativa de baixa antes do outro atendimento terminar.",
            })

    def test_only_active_session_owner_can_pass_or_close(self):
        app.start_order(self.order["id"], {"manutentor": "DANIEL", "pin": "482915"})

        with self.assertRaisesRegex(PermissionError, "Não existe atendimento ativo seu"):
            app.handoff_order(self.order["id"], {
                "manutentor": "FELIPE",
                "pin": "617304",
                "proximo_turno": "2",
                "observacao": "Não sou o responsável ativo.",
            })

        with self.assertRaisesRegex(PermissionError, "assuma esta OS"):
            app.close_order(self.order["id"], {
                "manutentor": "FELIPE",
                "pin": "617304",
                "atuacao": "Não sou o responsável ativo.",
            })


if __name__ == "__main__":
    unittest.main()
