import base64
from concurrent.futures import ThreadPoolExecutor
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

import app
from PIL import Image


class ProfilePermissionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_root = app.DATA_ROOT
        self.previous_bootstrap = app.BOOTSTRAP_TOKEN_USED
        app.DATA_ROOT = Path(self.temp_dir.name)
        app.BOOTSTRAP_TOKEN_USED = False
        app.initialize_storage()
        app.bootstrap_management_pin({
            "setup_token": app.BOOTSTRAP_TOKEN,
            "nome": "GESTOR TESTE",
            "pin": "739154",
            "confirmacao_pin": "739154",
        })
        self.manager = app.authenticate_profile("GESTOR TESTE", "739154")

    def tearDown(self):
        app.DATA_ROOT = self.previous_root
        app.BOOTSTRAP_TOKEN_USED = self.previous_bootstrap
        app.FAILED_PIN_ATTEMPTS.clear()
        app.ACTIVE_SESSIONS.clear()
        self.temp_dir.cleanup()

    def test_pwa_resources_are_public_without_exposing_api(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(base + "/manifest.webmanifest") as response:
                self.assertEqual(response.headers.get_content_type(), "application/manifest+json")
                manifest = json.load(response)
            for icon in manifest["icons"]:
                with urlopen(urljoin(base + "/", icon["src"])) as response:
                    self.assertEqual(response.headers.get_content_type(), "image/png")
                    with Image.open(BytesIO(response.read())) as image:
                        self.assertEqual(f"{image.width}x{image.height}", icon["sizes"])
            for path, content_type in [
                ("/service-worker.js", "text/javascript"),
                ("/offline.html", "text/html"),
            ]:
                with urlopen(base + path) as response:
                    self.assertEqual(response.headers.get_content_type(), content_type)
            with self.assertRaises(HTTPError) as error:
                urlopen(base + "/api/orders")
            self.assertEqual(error.exception.code, 401)
            error.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_supervisor_can_register_workers_but_not_change_roles(self):
        supervisor = app.register_profile({
            "nome": "SUPERVISOR TESTE",
            "nivel": "supervisor",
            "pin": "617304",
            "confirmacao_pin": "617304",
        }, self.manager)
        self.assertIn("view_history", supervisor["permissoes"])
        self.assertIn("register_people", supervisor["permissoes"])
        self.assertNotIn("manage_profiles", supervisor["permissoes"])
        self.assertNotIn("delete_profiles", supervisor["permissoes"])

        worker = app.register_profile({
            "nome": "TECNICO TESTE",
            "nivel": "manutentor",
            "pin": "482915",
            "confirmacao_pin": "482915",
        }, supervisor)
        self.assertEqual(worker["nivel"], "manutentor")
        with self.assertRaises(PermissionError):
            app.register_profile({
                "nome": "GESTOR FALSO",
                "nivel": "gestor",
                "pin": "915284",
                "confirmacao_pin": "915284",
            }, supervisor)
        with self.assertRaises(PermissionError):
            app.update_profile("SUPERVISOR TESTE", {"nivel": "gestor"}, supervisor)
        with self.assertRaises(PermissionError):
            app.delete_profile("TECNICO TESTE", supervisor)

    def test_manager_overrides_access_and_can_exclude_base_profile(self):
        custom_profile = app.register_profile({
            "nome": "MANUTENTOR CUSTOM",
            "nivel": "manutentor",
            "permissoes": ["open_os", "view_indicators"],
            "pin": "526193",
            "confirmacao_pin": "526193",
        }, self.manager)
        self.assertEqual(custom_profile["permissoes"], ["view_indicators"])

        app.delete_profile("DANIEL", self.manager)
        visible_names = {profile["nome"] for profile in app.auth_status()["perfis"]}
        self.assertNotIn("DANIEL", visible_names)
        self.assertIn("MANUTENTOR CUSTOM", visible_names)

    def test_last_manager_cannot_be_deleted_or_demoted(self):
        manager = app.update_profile("GESTOR TESTE", {"nivel": "gestor"}, self.manager)
        self.assertIn("manage_profiles", manager["permissoes"])
        self.assertIn("delete_profiles", manager["permissoes"])
        with self.assertRaisesRegex(ValueError, "Gestor principal"):
            app.update_profile("GESTOR TESTE", {"nivel": "supervisor"}, self.manager)
        with self.assertRaisesRegex(ValueError, "Gestor principal"):
            app.delete_profile("GESTOR TESTE", self.manager)

    def test_manager_permissions_are_enforced_and_principal_is_protected(self):
        restricted = app.register_profile({"nome": "GESTOR RESTRITO", "nivel": "gestor", "pin": "819274", "confirmacao_pin": "819274", "permissoes": ["view_history"]}, self.manager)
        self.assertEqual(restricted["permissoes"], ["view_history"])
        profile = app.authenticate_profile("GESTOR RESTRITO", "819274")
        self.assertTrue(app.has_permission(profile, "view_history"))
        self.assertFalse(app.has_permission(profile, "view_indicators"))
        self.assertFalse(app.has_permission(profile, "manage_profiles"))
        with self.assertRaises(PermissionError):
            app.update_profile("GESTOR TESTE", {"ativo": False}, profile)
        with self.assertRaisesRegex(ValueError, "Gestor principal"):
            app.update_profile("GESTOR TESTE", {"permissoes": []}, self.manager)

    def test_worker_codes_are_unique_including_inactive_profiles(self):
        worker = app.register_profile({"nome": "IVAN COLARES", "nivel": "manutentor", "funcao": "Eletricista", "pin": "001", "confirmacao_pin": "001"}, self.manager)
        self.assertEqual(worker["funcao"], "Eletricista")
        self.assertEqual(app.authenticate_profile("IVAN COLARES", "001")["nome"], "IVAN COLARES")
        session = app.login_worker_code("001")
        self.assertEqual(session["perfil"]["nome"], "IVAN COLARES")
        app.update_profile("IVAN COLARES", {"ativo": False}, self.manager)
        self.assertIsNone(app.get_session_profile(session["token"]))
        with self.assertRaises(PermissionError):
            app.authenticate_profile("IVAN COLARES", "001")
        with self.assertRaises(PermissionError):
            app.login_worker_code("001")
        with self.assertRaisesRegex(ValueError, "já pertence"):
            app.register_profile({"nome": "OUTRO", "nivel": "manutentor", "pin": "001", "confirmacao_pin": "001"}, self.manager)
        other = app.register_profile({"nome": "OUTRO", "nivel": "manutentor", "pin": "002", "confirmacao_pin": "002"}, self.manager)
        with self.assertRaisesRegex(ValueError, "já pertence"):
            app.update_profile(other["nome"], {"pin": "001", "confirmacao_pin": "001"}, self.manager)
        with self.assertRaisesRegex(ValueError, "código de liberação"):
            app.update_profile("GESTOR TESTE", {"nivel": "manutentor"}, self.manager)

    def test_multiple_principal_managers_and_credential_changes(self):
        second = app.register_profile({"nome": "SEGUNDO PRINCIPAL", "nivel": "gestor", "principal": True, "pin": "819274", "confirmacao_pin": "819274", "permissoes": []}, self.manager)
        self.assertTrue(second["principal"])
        self.assertEqual(set(second["permissoes"]), set(app.PERMISSIONS))
        second_actor = app.authenticate_profile("SEGUNDO PRINCIPAL", "819274")
        app.update_profile("GESTOR TESTE", {"pin": "163528", "confirmacao_pin": "163528"}, second_actor)
        self.assertTrue(app.authenticate_profile("GESTOR TESTE", "163528")["principal"])
        supervisor = app.register_profile({"nome": "SUPERVISOR", "nivel": "supervisor", "pin": "617304", "confirmacao_pin": "617304"}, self.manager)
        worker = app.register_profile({"nome": "TECNICO", "nivel": "manutentor", "pin": "001", "confirmacao_pin": "001"}, self.manager)
        for profile, new_code in [(supervisor, "753159"), (worker, "002")]:
            session = app.login_profile(profile["nome"], "617304" if profile == supervisor else "001")
            app.update_profile(profile["nome"], {"pin": new_code, "confirmacao_pin": new_code}, second_actor)
            self.assertIsNone(app.get_session_profile(session["token"]))
            self.assertEqual(app.authenticate_profile(profile["nome"], new_code)["nome"], profile["nome"])
        normal = app.register_profile({"nome": "GESTOR COMUM", "nivel": "gestor", "pin": "528693", "confirmacao_pin": "528693"}, second_actor)
        with self.assertRaisesRegex(ValueError, "nova senha ou código"):
            app.update_profile(normal["nome"], {"confirmacao_pin": "294681"}, second_actor)
        app.update_profile(normal["nome"], {"pin": "294681", "confirmacao_pin": "294681"}, second_actor)
        normal_actor = app.authenticate_profile(normal["nome"], "294681")
        with self.assertRaises(PermissionError):
            app.update_profile(normal["nome"], {"principal": True}, normal_actor)
        with self.assertRaises(PermissionError):
            app.register_profile({"nome": "GESTOR FALSO", "nivel": "gestor", "principal": True, "pin": "793158", "confirmacao_pin": "793158"}, normal_actor)
        self.assertTrue(app.update_profile(normal["nome"], {"principal": True}, second_actor)["principal"])

    def test_worker_code_login_locks_out_after_failed_attempts(self):
        app.register_profile({"nome": "IVAN", "nivel": "manutentor", "pin": "001", "confirmacao_pin": "001"}, self.manager)
        for _ in range(app.PIN_MAX_ATTEMPTS):
            with self.assertRaisesRegex(PermissionError, "Código inválido"):
                app.login_worker_code("999")
        with self.assertRaisesRegex(PermissionError, "Muitas tentativas"):
            app.login_worker_code("001")

    def test_simultaneous_failed_logins_respect_attempt_limit(self):
        def attempt(_):
            try:
                app.authenticate_profile("GESTOR TESTE", "000000")
            except PermissionError as error:
                return str(error)
            self.fail("A autenticação deveria falhar.")

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(attempt, range(8)))
        self.assertEqual(sum("PIN incorreto" in result for result in results), app.PIN_MAX_ATTEMPTS)
        self.assertEqual(sum("Muitas tentativas" in result for result in results), 8 - app.PIN_MAX_ATTEMPTS)

    def test_health_and_read_only_storage_readiness(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        token = app.login_profile("GESTOR TESTE", "739154")["token"]

        def get(path, authenticated=True):
            try:
                headers = {"Authorization": f"Bearer {token}"} if authenticated else {}
                with urlopen(Request(base_url + path, headers=headers)) as response:
                    return response.status, json.load(response), response.headers.get("Cache-Control")
            except HTTPError as error:
                with error:
                    return error.code, json.load(error), error.headers.get("Cache-Control")

        try:
            self.assertEqual(get("/health"), (200, {"status": "ok"}, "no-store"))
            self.assertEqual(get("/ready", authenticated=False)[0], 401)
            with patch("builtins.print") as printed:
                self.assertEqual(get("/health?query=informacao-reservada")[0], 200)
                self.assertNotIn("informacao-reservada", str(printed.call_args_list))
            self.assertEqual(get("/ready"), (200, {"status": "disponivel", "verificacao": "leitura"}, "no-store"))
            app.DATA_ROOT = Path(self.temp_dir.name) / "ausente"
            with patch.object(app.AppHandler, "_current_profile", return_value=self.manager):
                self.assertEqual(get("/ready"), (503, {"status": "indisponivel", "verificacao": "leitura"}, "no-store"))
            self.assertFalse(app.DATA_ROOT.exists())
            app.DATA_ROOT = Path(self.temp_dir.name)
            database = next((app.DATA_ROOT / "Registros OS").rglob("*.json"))
            database.write_text("{", encoding="utf-8")
            self.assertEqual(get("/ready"), (503, {"status": "indisponivel", "verificacao": "leitura"}, "no-store"))
            self.assertEqual(get("/health")[0], 200)
        finally:
            server.shutdown()
            server.server_close()

    def test_startup_rejects_missing_storage_directory(self):
        app.DATA_ROOT = Path(self.temp_dir.name) / "ausente"
        with self.assertRaisesRegex(FileNotFoundError, "Diretório de dados indisponível"):
            app.main()
        self.assertFalse(app.DATA_ROOT.exists())

    def test_http_routes_apply_profile_permissions(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.AppHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        session_credentials = {}

        def request(method, path, payload=None, token=None, expected_status=200, origin=None, confirm=True, binary=False):
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            if payload is not None and token in session_credentials and confirm:
                payload = {"confirmacao_credencial": session_credentials[token], **payload}
            if origin:
                headers["Origin"] = origin
                headers["Sec-Fetch-Site"] = "cross-site"
            http_request = Request(
                base_url + path,
                data=None if payload is None else json.dumps(payload).encode("utf-8"),
                headers=headers,
                method=method,
            )
            try:
                with urlopen(http_request) as response:
                    result = response.read() if binary else json.load(response)
                    self.assertEqual(response.status, expected_status)
                    if path in {"/api/auth/login", "/api/auth/worker-login"}:
                        session_credentials[result["token"]] = payload.get("pin", payload.get("codigo"))
                    return result
            except HTTPError as error:
                try:
                    result = json.loads(error.read())
                finally:
                    error.close()
                self.assertEqual(error.code, expected_status, result)
                return result

        try:
            self.assertEqual(request("GET", "/api/orders", expected_status=401)["erro"], "Entre com seu perfil para continuar.")
            for path in (
                "/ready", "/api/options/os", "/api/orders/public-open", "/api/orders/lookup?query=1",
                "/api/orders/OS%2001/report.pdf", "/api/orders/OS%2001/images/abertura/1",
                "/api/preventives", "/api/backups", "/api/auth/status", "/api/auth/profiles",
                "/api/auth/me", "/api/config", "/api/analysis", "/api/export/orders.csv",
            ):
                request("GET", path, expected_status=401)
            for path in (
                "/api/orders", "/api/preventives", "/api/auth/logout", "/api/auth/profiles",
                "/api/auth/profiles/update", "/api/auth/profiles/delete",
                "/api/orders/OS%2001/start", "/api/orders/OS%2001/handoff",
                "/api/orders/OS%2001/close", "/api/orders/OS%2001/delete",
            ):
                request("POST", path, {}, expected_status=401)
            self.assertNotIn("login_options", request("GET", "/api/auth/options"))
            manager_login = request("POST", "/api/auth/login", {"nome": "GESTOR TESTE", "pin": "739154"})
            options = request("GET", "/api/options/os", token=manager_login["token"])
            self.assertIn("maquinas_no_indicador", options)
            order = request("POST", "/api/orders", {
                "maquina": "MAQUINA TESTE", "sintomas": "Falha", "solicitante": "Visitante", "natureza_manutencao": "Elétrica",
            }, token=manager_login["token"], expected_status=201)
            self.assertEqual(order["aberta_por"], "GESTOR TESTE")
            self.assertEqual(order["natureza_manutencao"], "Elétrica")
            public_orders = request("GET", "/api/orders/public-open", token=manager_login["token"])
            self.assertEqual(len(public_orders), 1)
            self.assertEqual(public_orders[0]["solicitante"], "Visitante")
            self.assertNotIn("sintomas", public_orders[0])
            self.assertNotIn("eventos", public_orders[0])
            self.assertEqual(public_orders[0]["aguardando_desde"], f"{order['data_abertura']}T{order['hora_abertura']}")
            request("POST", "/api/orders", {"maquina": "MAQUINA TESTE"}, token=manager_login["token"], expected_status=400)
            request("POST", "/api/orders", {"maquina": "M", "sintomas": "Falha", "solicitante": "  ", "natureza_manutencao": "Elétrica"}, token=manager_login["token"], expected_status=400)
            request("POST", "/api/orders", {"maquina": "M", "sintomas": "Falha", "solicitante": None, "natureza_manutencao": "Elétrica"}, token=manager_login["token"], expected_status=400)
            request("POST", "/api/orders", {"maquina": "M", "sintomas": "Falha", "solicitante": "Visitante", "natureza_manutencao": "Predial"}, token=manager_login["token"], expected_status=400)
            request("POST", "/api/orders", {"maquina": "M", "sintomas": "Falha", "solicitante": "Visitante"}, token=manager_login["token"], expected_status=400)
            request("POST", "/api/orders", {"maquina": "MAQUINA TESTE", "sintomas": "Falha"}, expected_status=403, origin="https://nao-reicon.example")
            request("POST", f"/api/orders/{order['id'].replace(' ', '%20')}/start", {}, expected_status=401)
            encoded_order_id = order["id"].replace(" ", "%20")
            request("GET", "/api/orders/lookup?query=MAQUINA", expected_status=401)
            request("GET", f"/api/orders/{encoded_order_id}/images/abertura/1", expected_status=401)
            request("GET", f"/api/orders/{encoded_order_id}/report.pdf", expected_status=401)
            request("GET", "/api/config", expected_status=401)
            request("GET", "/api/analysis", expected_status=401)
            request("POST", "/api/auth/login", {"nome": "GESTOR TESTE", "pin": "739154"}, expected_status=403, origin="https://nao-reicon.example")
            lookup = request("GET", "/api/orders/lookup?query=MAQUINA", token=manager_login["token"])
            self.assertEqual([item["id"] for item in lookup], [order["id"]])
            for term in ("1", "01", "OS%2001"):
                lookup = request("GET", f"/api/orders/lookup?query={term}", token=manager_login["token"])
                self.assertEqual([item["id"] for item in lookup], [order["id"]])
            report = request("GET", f"/api/orders/{encoded_order_id}/report.pdf", token=manager_login["token"], binary=True)
            self.assertTrue(report.startswith(b"%PDF"))
            candidate = {"nome": "GESTOR SEM CONFIRMACAO", "nivel": "gestor", "pin": "819274", "confirmacao_pin": "819274"}
            request("POST", "/api/auth/profiles", candidate, manager_login["token"], 403, confirm=False)
            request("POST", "/api/auth/profiles", {**candidate, "confirmacao_credencial": "000000"}, manager_login["token"], 403)
            self.assertNotIn("GESTOR SEM CONFIRMACAO", {profile["nome"] for profile in request("GET", "/api/auth/status", token=manager_login["token"])["perfis"]})
            request("POST", "/api/auth/profiles", {"nome": "GESTOR RESTRITO", "nivel": "gestor", "pin": "819274", "confirmacao_pin": "819274", "permissoes": ["view_history"]}, manager_login["token"], 201)
            request("POST", "/api/auth/profiles", {"nome": "GESTOR COMUM HTTP", "nivel": "gestor", "pin": "742861", "confirmacao_pin": "742861"}, manager_login["token"], 201)
            common_manager = request("POST", "/api/auth/login", {"nome": "GESTOR COMUM HTTP", "pin": "742861"})
            protected_mutations = [
                ("/api/auth/profiles/update", {"profile_name": "GESTOR RESTRITO", "ativo": False}),
                ("/api/auth/profiles/delete", {"profile_name": "GESTOR RESTRITO"}),
                ("/api/preventives", {"atividade": "Teste"}),
                (f"/api/orders/{order['id'].replace(' ', '%20')}/start", {}),
            ]
            for path, body in protected_mutations:
                request("POST", path, body, manager_login["token"], 403, confirm=False)
            restricted = next(profile for profile in request("GET", "/api/auth/status", token=manager_login["token"])["perfis"] if profile["nome"] == "GESTOR RESTRITO")
            self.assertTrue(restricted["ativo"])
            self.assertEqual(request("GET", "/api/orders/public-open", token=manager_login["token"])[0]["status"], "aberta")
            limited_login = request("POST", "/api/auth/login", {"nome": "GESTOR RESTRITO", "pin": "819274"})
            self.assertEqual(limited_login["perfil"]["permissoes"], ["view_history"])
            request("GET", "/api/orders", token=limited_login["token"])
            request("GET", "/api/analysis", token=limited_login["token"], expected_status=403)
            request("GET", "/api/auth/status", token=limited_login["token"], expected_status=403)
            request("POST", "/api/auth/profiles/update", {"profile_name": "GESTOR RESTRITO", "permissoes": ["view_indicators"]}, manager_login["token"])
            request("GET", "/api/orders", token=limited_login["token"], expected_status=401)
            limited_login = request("POST", "/api/auth/login", {"nome": "GESTOR RESTRITO", "pin": "819274"})
            request("GET", "/api/orders", token=limited_login["token"], expected_status=403)
            request("GET", "/api/analysis?year=2026&month=12", token=limited_login["token"])
            request("POST", "/api/auth/profiles", {"nome": "IVAN COLARES", "nivel": "manutentor", "funcao": "Eletricista", "pin": "001", "confirmacao_pin": "001"}, manager_login["token"], 201)
            request("POST", "/api/orders", {"maquina": "M", "sintomas": "Falha", "solicitante": "  ivan   colares ", "natureza_manutencao": "Elétrica"}, token=manager_login["token"], expected_status=403)
            request("POST", "/api/orders", {"maquina": "M", "sintomas": "Falha", "solicitante": "joao", "natureza_manutencao": "Elétrica"}, token=manager_login["token"], expected_status=403)
            self.assertEqual(len(request("GET", "/api/orders/public-open", token=manager_login["token"])), 1)
            request("POST", "/api/auth/worker-login", {"codigo": "999"}, expected_status=403)
            worker_login = request("POST", "/api/auth/worker-login", {"codigo": "001"})
            self.assertEqual(worker_login["perfil"]["nome"], "IVAN COLARES")
            indicator_login = request("POST", "/api/auth/login", {"nome": "IVAN COLARES", "pin": "001"})
            self.assertEqual(indicator_login["perfil"]["nome"], "IVAN COLARES")
            self.assertEqual(request("GET", "/api/analysis?year=2026&month=12", token=indicator_login["token"])["individual"]["nome"], "IVAN COLARES")
            worker_analysis = request("GET", "/api/analysis?year=2026&month=12", token=worker_login["token"])
            self.assertEqual(worker_analysis["individual"]["nome"], "IVAN COLARES")
            self.assertEqual(worker_analysis["individual_anual"]["nome"], "IVAN COLARES")
            self.assertEqual(len(worker_analysis["evolucao_mensal"]), 12)
            self.assertEqual(worker_analysis["meta_indice_parada"], 0.05)
            self.assertNotIn("manutentores", worker_analysis)
            self.assertNotIn("DANIEL", json.dumps(worker_analysis, ensure_ascii=False))
            forged = request("GET", "/api/analysis?year=2026&month=12&manutentor=DANIEL", token=worker_login["token"])
            self.assertEqual(forged["individual"]["nome"], "IVAN COLARES")
            management_analysis = request("GET", "/api/analysis?year=2026&month=12", token=manager_login["token"])
            self.assertEqual(worker_analysis["equipe"]["utilizacao"], management_analysis["resumo"]["utilizacao_equipe"])
            self.assertEqual(worker_analysis["evolucao_mensal"][0]["indice_parada"], management_analysis["evolucao_mensal"][0]["indice_parada"])
            request("GET", "/api/analysis?year=2026&month=13", token=worker_login["token"], expected_status=400)
            self.assertNotIn("open_os", worker_login["perfil"]["permissoes"])
            delete_path = f"/api/orders/{order['id'].replace(' ', '%20')}/delete"
            request("POST", delete_path, {}, expected_status=401)
            request("POST", delete_path, {}, worker_login["token"], 403)
            self.assertTrue(request("GET", f"/api/orders/{encoded_order_id}/report.pdf", token=worker_login["token"], binary=True).startswith(b"%PDF"))
            limited_manager_order = request("POST", "/api/orders", {
                "maquina": "MAQUINA LIMITADA",
                "sintomas": "Falha para teste de exclusão",
                "solicitante": "Visitante",
                "natureza_manutencao": "Elétrica",
            }, token=manager_login["token"], expected_status=201)
            limited_manager_delete_path = f"/api/orders/{limited_manager_order['id'].replace(' ', '%20')}/delete"
            self.assertEqual(
                request("POST", limited_manager_delete_path, {}, limited_login["token"])["excluida"],
                limited_manager_order["id"],
            )
            manager_order = request("POST", "/api/orders", {
                "maquina": "OUTRA MAQUINA",
                "sintomas": "Falha para teste de exclusão",
                "solicitante": "Visitante",
                "natureza_manutencao": "Elétrica",
            }, token=manager_login["token"], expected_status=201)
            manager_delete_path = f"/api/orders/{manager_order['id'].replace(' ', '%20')}/delete"
            self.assertEqual(
                request("POST", manager_delete_path, {}, common_manager["token"])["excluida"],
                manager_order["id"],
            )
            request("POST", delete_path, {}, manager_login["token"], 403, confirm=False)
            request("POST", delete_path, {"confirmacao_credencial": "000000"}, manager_login["token"], 403)
            request("POST", "/api/orders", {"maquina": "M", "sintomas": "Falha", "solicitante": "Ivan", "natureza_manutencao": "Elétrica"}, worker_login["token"], 403)
            self.assertEqual(len(request("GET", "/api/orders/public-open", token=manager_login["token"])), 1)
            order_path = f"/api/orders/{order['id'].replace(' ', '%20')}/start"
            request("POST", order_path, {"manutentor": "IVAN COLARES", "pin": "999"}, worker_login["token"], 403)
            started = request("POST", order_path, {"manutentor": "IVAN COLARES", "pin": "001"}, worker_login["token"])
            self.assertEqual(started["atendimentos"][0]["manutentor"], "IVAN COLARES")
            request("GET", "/api/auth/me", token=worker_login["token"], expected_status=401)
            public_order = request("GET", "/api/orders/public-open", token=manager_login["token"])[0]
            self.assertEqual(public_order["status"], "em_andamento")
            self.assertIsNone(public_order["aguardando_desde"])
            self.assertEqual(public_order["manutentores"], ["IVAN COLARES"])
            handoff_path = order_path.replace("/start", "/handoff")
            worker_login = request("POST", "/api/auth/worker-login", {"codigo": "001"})
            self.assertTrue(request("GET", f"/api/orders/{encoded_order_id}/report.pdf", token=worker_login["token"], binary=True).startswith(b"%PDF"))
            request("POST", handoff_path, {
                "manutentor": "IVAN COLARES",
                "proximo_turno": "2",
                "observacao": "Sem código.",
            }, worker_login["token"], 403)
            handed_off = request("POST", handoff_path, {"manutentor": "IVAN COLARES", "pin": "001", "proximo_turno": "2", "observacao": "Informação reservada"}, worker_login["token"])
            request("GET", "/api/auth/me", token=worker_login["token"], expected_status=401)
            public_order = request("GET", "/api/orders/public-open", token=manager_login["token"])[0]
            self.assertEqual(public_order["status"], "aguardando_retomada")
            self.assertEqual(public_order["aguardando_desde"], handed_off["eventos"][-1]["em"])
            self.assertNotIn("Informação reservada", json.dumps(public_order, ensure_ascii=False))
            worker_login = request("POST", "/api/auth/worker-login", {"codigo": "001"})
            self.assertTrue(request("GET", f"/api/orders/{encoded_order_id}/report.pdf", token=worker_login["token"], binary=True).startswith(b"%PDF"))

            image_buffer = BytesIO()
            Image.new("RGB", (4, 4), "red").save(image_buffer, format="PNG")
            image = {"nome": "teste.png", "data_url": "data:image/png;base64," + base64.b64encode(image_buffer.getvalue()).decode("ascii")}
            closing_order = request("POST", "/api/orders", {
                "maquina": "MAQUINA PARA BAIXA",
                "sintomas": "Teste de encerramento",
                "solicitante": "Visitante",
                "natureza_manutencao": "Elétrica",
                "imagens_abertura": [image],
            }, token=manager_login["token"], expected_status=201)
            closing_order_path = f"/api/orders/{closing_order['id'].replace(' ', '%20')}"
            worker_login = request("POST", "/api/auth/worker-login", {"codigo": "001"})
            request("POST", f"{closing_order_path}/start", {
                "manutentor": "IVAN COLARES",
                "pin": "001",
            }, worker_login["token"])
            request("GET", "/api/auth/me", token=worker_login["token"], expected_status=401)
            worker_login = request("POST", "/api/auth/worker-login", {"codigo": "001"})
            request("POST", f"{closing_order_path}/close", {
                "manutentor": "IVAN COLARES",
                "atuacao": "Sem código.",
            }, worker_login["token"], 403)
            closed = request("POST", f"{closing_order_path}/close", {
                "manutentor": "IVAN COLARES",
                "pin": "001",
                "atuacao": "Teste de baixa validado.",
                "imagens_fechamento": [image],
            }, worker_login["token"])
            self.assertEqual(closed["status"], "fechada")
            request("GET", "/api/auth/me", token=worker_login["token"], expected_status=401)

            worker_login = request("POST", "/api/auth/worker-login", {"codigo": "001"})
            self.assertTrue(request("GET", f"{closing_order_path}/report.pdf", token=worker_login["token"], binary=True).startswith(b"%PDF"))
            for stage in ("abertura", "baixa"):
                self.assertTrue(request("GET", f"{closing_order_path}/images/{stage}/1", token=worker_login["token"], binary=True).startswith(b"\xff\xd8"))
            lookup = request("GET", f"/api/orders/lookup?query={closing_order['numero']}", token=worker_login["token"])
            self.assertEqual([item["id"] for item in lookup], [closing_order["id"]])
            request("POST", "/api/auth/profiles/update", {"profile_name": "IVAN COLARES", "ativo": False}, manager_login["token"])
            request("POST", "/api/orders", {"maquina": "M", "sintomas": "Falha", "solicitante": "IVAN COLARES", "natureza_manutencao": "Elétrica"}, token=manager_login["token"], expected_status=403)
            request("GET", "/api/orders", token=worker_login["token"], expected_status=401)
            request("POST", "/api/auth/worker-login", {"codigo": "001"}, expected_status=403)
            supervisor = request("POST", "/api/auth/profiles", {
                "nome": "SUPERVISOR HTTP",
                "nivel": "supervisor",
                "pin": "617304",
                "confirmacao_pin": "617304",
            }, manager_login["token"], 201)
            supervisor_login = request("POST", "/api/auth/login", {"nome": supervisor["nome"], "pin": "617304"})
            request("GET", "/api/auth/status", token=supervisor_login["token"])
            request("POST", "/api/auth/profiles/update", {
                "profile_name": "SUPERVISOR HTTP",
                "nivel": "gestor",
            }, supervisor_login["token"], 403)
            request("POST", "/api/auth/profiles", {
                "nome": "MANUTENTOR HTTP",
                "nivel": "manutentor",
                "permissoes": ["view_queue", "view_indicators"],
                "pin": "526193",
                "confirmacao_pin": "526193",
            }, manager_login["token"], 201)
            requester_login = request("POST", "/api/auth/login", {"nome": "MANUTENTOR HTTP", "pin": "526193"})
            options = request("GET", "/api/options/os", token=requester_login["token"])
            self.assertIn("turnos", options)
            request("GET", "/api/config", token=requester_login["token"], expected_status=403)
            request("GET", "/api/preventives", token=requester_login["token"], expected_status=403)
            own_analysis = request("GET", "/api/analysis?year=2026&month=12", token=requester_login["token"])
            self.assertEqual(own_analysis["individual"]["nome"], "MANUTENTOR HTTP")
            self.assertNotIn("IVAN COLARES", json.dumps(own_analysis, ensure_ascii=False))
            request("POST", delete_path, {}, supervisor_login["token"], 403)
            result = request("POST", delete_path, {}, manager_login["token"])
            self.assertEqual(result["excluida"], order["id"])
            self.assertEqual(request("GET", "/api/orders/public-open", token=manager_login["token"]), [])
            remaining_orders = request("GET", "/api/orders", token=manager_login["token"])
            self.assertEqual([item["id"] for item in remaining_orders], [closing_order["id"]])
            self.assertEqual(request("GET", "/api/analysis?year=2026&month=12", token=manager_login["token"])["resumo"]["os_no_periodo"], 1)
            request("POST", delete_path, {}, manager_login["token"], 404)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
