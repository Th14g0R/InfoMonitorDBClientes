// Executa a lógica real de static/escala.js (sem DOM) para o estado recebido no stdin
// e imprime, por semana, o sábado, a equipe e as folgas de segunda a sexta.
'use strict';
const path = require('path');
const escala = require(path.join(__dirname, '..', 'static', 'escala.js'));

let entrada = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (c) => { entrada += c; });
process.stdin.on('end', () => {
  escala.definirEstado(JSON.parse(entrada));
  const semanas = escala.calc().map((s) => ({
    sabado: escala.fmt(s.sab),
    equipe: s.T,
    folgas: s.dias.map((d) => d.folgas),
    alertas: s.al.length,
  }));
  process.stdout.write(JSON.stringify(semanas));
});
