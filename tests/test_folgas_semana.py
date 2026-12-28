import sqlite3
import unittest
from datetime import date
from unittest.mock import patch

import escala_trabalho as escala


class FolgasSemanaTest(unittest.TestCase):
    def setUp(self):
        self.estado = escala.estado_padrao()
        self.ref = date(2026, 12, 28)

    def test_virada_e_rodizio(self):
        dias = escala.folgas_semana(self.estado, date(2027, 1, 3))
        self.assertEqual(list(dias.values()), [[n] for n in
                         ("Anndro", "Alisson", "Darkison", "Murilo", "Igor")])
        self.assertTrue(all(date.fromisoformat(d).weekday() < 5 for d in dias))
        self.assertEqual(escala.folgas_semana(self.estado, date(2027, 1, 11))["2027-01-11"], ["Igor"])
        self.assertFalse(any(escala.folgas_semana(self.estado, date(2026, 12, 14)).values()))
        self.assertEqual(escala.folgas_semana(self.estado, date(2027, 12, 28)), {})

    def test_ajustes_e_ausencias(self):
        self.estado["folgas"] = {"2026-12-28": [], "2026-12-29": ["Anndro", "Alisson", "Igor"],
                                 "2027-01-02": ["Anndro"]}
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE funcionarios(id, nome, ativo);
            INSERT INTO funcionarios VALUES (1,'Anndro Silva',1),(2,'Alisson',1),
                (3,'Igor A',1),(4,'Igor B',1),(5,'Murilo',0);
            CREATE TABLE ausencias(funcionario_id, data_inicio, data_fim);
            INSERT INTO ausencias VALUES (2,'2026-12-28','2026-12-30');
        """)
        with patch.object(escala, "ler_estado", return_value=self.estado):
            self.assertEqual(escala.folgas_automaticas(conn, self.ref),
                             [(1, "Anndro Silva", "2026-12-29")])
