'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const { calc, definirEstado, fmt } = require('../static/escala.js');

// Dados de referência da seção 2, independentes do cálculo do calendário.
const semanasEsperadas = [
  ['2026-12-19', 'amarela', [[], [], [], [], []]],
  ['2026-12-26', 'verde', [['Bruno'], ['Carol'], ['Davi'], ['Germano'], ['Wendel']]],
  ['2027-01-02', 'amarela', [['Anndro'], ['Alisson'], ['Darkison'], ['Murilo'], ['Igor']]],
  ['2027-01-09', 'verde', [['Wendel'], ['Bruno'], ['Carol'], ['Davi'], ['Germano']]],
  ['2027-01-16', 'amarela', [['Igor'], ['Anndro'], ['Alisson'], ['Darkison'], ['Murilo']]],
  ['2027-03-06', 'verde', [['Bruno'], ['Carol'], ['Davi'], ['Germano'], ['Wendel']]],
  ['2027-03-13', 'amarela', [['Anndro'], ['Alisson'], ['Darkison'], ['Murilo'], ['Igor']]],
];

function montarCalendario() {
  const estado = {
    v: 2,
    inicio: '2026-12-19',
    semanas: 13,
    equipeInicio: 'amarela',
    semanaInicialSemFolga: true,
    equipes: {
      verde: { nome: 'Verde', membros: ['Bruno', 'Carol', 'Davi', 'Germano', 'Wendel'] },
      amarela: { nome: 'Amarela', membros: ['Anndro', 'Alisson', 'Darkison', 'Murilo', 'Igor'] },
    },
    folgas: {},
    sabados: {},
    setores: [],
    feriados: [],
    eventos: [],
    usarNacionais: false,
  };
  definirEstado(estado);
  return new Map(calc().map(({ sab, T, dias }) => [
    fmt(sab), [T, dias.map(({ folgas }) => folgas)],
  ]));
}

test('rodízio reproduz as sete semanas da seção 2', () => {
  const calendario = montarCalendario();
  for (const [data, equipe, folgas] of semanasEsperadas) {
    assert.deepEqual(calendario.get(data), [equipe, folgas], data);
  }
});


