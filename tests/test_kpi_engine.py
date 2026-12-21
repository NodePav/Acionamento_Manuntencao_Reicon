import json
import unittest
from datetime import datetime
from pathlib import Path

from kpi_engine import calculate_kpis, classify_opening_shift, order_timeline


CONFIG_PATH = Path(__file__).resolve().parents[1] / "Configuracoes" / "regras_2027.json"


def make_order(order_id, opening_date, opening_time, start_time, close_time, machine="EXT 75 ALFA", maintainer="ELISON", priority="MÉDIA", stopped="Sim"):
    return {
        "id": order_id,
        "status": "fechada",
        "data_abertura": opening_date,
        "hora_abertura": opening_time,
        "data_inicio": opening_date,
        "hora_inicio": start_time,
        "data_fechamento": opening_date,
        "hora_fechamento": close_time,
        "maquina": machine,
        "maquina_kpi": "EXT 75 ALFA",
        "parada": stopped,
        "prioridade": priority,
        "manutentores": [maintainer] if maintainer else [],
        "sintomas": "Falha de teste",
    }


class KpiEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    def test_calendar_denominator_and_machine_alias(self):
        orders = [
            make_order("OS 01", "2027-01-04", "08:00", "09:00", "11:00", machine="Extrusora 75 Alfa", priority="ALTA"),
            make_order("OS 02", "2027-12-05", "08:00", "09:00", "10:00", machine="EXT75 ALFA"),
        ]

        result = calculate_kpis(orders, [], self.config, 2027, 1)

        self.assertEqual(result["resumo"]["horas_parada_indice"], 3)
        self.assertAlmostEqual(result["resumo"]["indice_parada"], 3 / 744)
        self.assertEqual(result["maquinas"]["ranking"][0]["maquina"], "EXT 75 ALFA")
        self.assertEqual(result["ano_completo"]["maquinas"]["ranking"][0]["os"], 2)

    def test_opening_time_maps_to_workbook_turn_boundaries(self):
        expected = {"06:00": 1, "13:22": 2, "22:40": 3, "02:15": 3}
        for opening_time, expected_shift in expected.items():
            with self.subTest(opening_time=opening_time):
                self.assertEqual(
                    classify_opening_shift({"data_abertura": "2027-01-04", "hora_abertura": opening_time}, self.config),
                    expected_shift,
                )

    def test_preventive_and_work_order_overlap_is_counted_once(self):
        orders = [make_order("OS 01", "2027-01-04", "08:00", "09:00", "11:00")]
        preventives = [{
            "data_inicio": "2027-01-04",
            "hora_inicio": "10:00",
            "data_fim": "2027-01-04",
            "hora_fim": "12:00",
            "executores": ["ELISON"],
            "desconto_intervalo_horas": 0.25,
        }]

        result = calculate_kpis(orders, preventives, self.config, 2027, 1)
        elison = next(worker for worker in result["manutentores"]["resumo"] if worker["nome"] == "ELISON")

        self.assertEqual(elison["horas_os_sem_sobreposicao"], 2)
        self.assertEqual(elison["horas_ocupadas"], 2.75)
        self.assertEqual(result["preventivas"]["horas"], 1.75)

    def test_cycle_comparison_and_maintainer_top_wait(self):
        previous = make_order("OS 00", "2026-12-20", "07:00", "10:00", "11:00")
        current = make_order("OS 01", "2027-01-05", "08:00", "10:30", "11:30")

        result = calculate_kpis([previous, current], [], self.config, 2027, 1)
        cycle = result["comparativo_ciclos"]
        elison = next(worker for worker in result["ano_completo"]["manutentores"]["resumo"] if worker["nome"] == "ELISON")

        self.assertEqual(cycle["vigencia"], "2027-01-01")
        self.assertEqual(cycle["anterior"][0]["os"], 1)
        self.assertEqual(cycle["novo"][0]["os"], 1)
        self.assertEqual(elison["top_chegada"][0]["os"], "OS 01")

    def test_handoff_sessions_calculate_each_maintainer_separately(self):
        order = make_order("OS 10", "2027-01-04", "08:00", "09:00", "15:00", maintainer="DANIEL")
        order["manutentores"] = ["DANIEL", "FELIPE"]
        order["atendimentos"] = [
            {
                "manutentor": "DANIEL",
                "status": "passado",
                "data_inicio": "2027-01-04",
                "hora_inicio": "09:00",
                "data_fim": "2027-01-04",
                "hora_fim": "12:00",
                "turno_inicio": 1,
            },
            {
                "manutentor": "FELIPE",
                "status": "concluido",
                "data_inicio": "2027-01-04",
                "hora_inicio": "13:00",
                "data_fim": "2027-01-04",
                "hora_fim": "15:00",
                "turno_inicio": 2,
            },
        ]

        result = calculate_kpis([order], [], self.config, 2027, 1)
        daniel = next(worker for worker in result["manutentores"]["resumo"] if worker["nome"] == "DANIEL")
        felipe = next(worker for worker in result["manutentores"]["resumo"] if worker["nome"] == "FELIPE")

        self.assertEqual((daniel["chegada_media_horas"], daniel["atuacao_media_horas"]), (1, 3))
        self.assertEqual((felipe["chegada_media_horas"], felipe["atuacao_media_horas"]), (1, 2))

    def test_timeline_separates_initial_wait_handoff_wait_and_active_time(self):
        order = make_order("OS 11", "2027-01-04", "08:00", "09:00", "15:30", maintainer="DANIEL")
        order["atendimentos"] = [
            {"manutentor": "DANIEL", "status": "passado", "data_inicio": "2027-01-04", "hora_inicio": "09:00",
             "data_fim": "2027-01-04", "hora_fim": "12:00", "turno_inicio": 1},
            {"manutentor": "FELIPE", "status": "concluido", "data_inicio": "2027-01-04", "hora_inicio": "13:30",
             "data_fim": "2027-01-04", "hora_fim": "15:30", "turno_inicio": 2},
        ]

        timeline = order_timeline(order)

        self.assertEqual(timeline["chegada_h"], 1)
        self.assertEqual(timeline["espera_turno_h"], 1.5)
        self.assertEqual(timeline["atuacao_h"], 5)
        self.assertEqual(timeline["total_h"], 7.5)

        result = calculate_kpis([order], [], self.config, 2027, 1)
        self.assertEqual(result["resumo"]["atuacao_media_horas"], 5)
        self.assertEqual(result["resumo"]["espera_turno_media_horas"], 1.5)
        self.assertEqual(result["resumo"]["horas_parada_total"], 7.5)
        self.assertEqual(result["evolucao_mensal"][0]["horas_espera_turno"], 1.5)

    def test_open_order_wait_grows_until_now(self):
        order = make_order("OS 12", "2027-01-04", "08:00", "", "")
        order.update(status="aberta", data_inicio=None, hora_inicio=None, data_fechamento=None, hora_fechamento=None, manutentores=[])

        timeline = order_timeline(order, datetime(2027, 1, 4, 10, 30))

        self.assertIsNone(timeline["chegada_h"])
        self.assertEqual(timeline["espera_agora_h"], 2.5)
        self.assertEqual(timeline["total_h"], 2.5)


if __name__ == "__main__":
    unittest.main()