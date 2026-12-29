async function carregarRTC() {
  const aviso = document.createElement('p');
  aviso.setAttribute('role', 'status');
  aviso.textContent = 'Carregando dados da reforma tributária…';
  const area = document.querySelector('.sidebar').parentElement;
  area.before(aviso);
  area.inert = true;
  try {
    const resposta = await fetch('/static/rtc_dados.json?v=rtc-20261217-1', { cache: 'force-cache' });
    if (!resposta.ok) throw new Error('HTTP ' + resposta.status);
    window.__DATA__ = await resposta.json();
  } catch {
    aviso.textContent = 'Não foi possível carregar os dados. ';
    const tentar = document.createElement('button');
    tentar.textContent = 'Tentar novamente';
    tentar.onclick = () => { aviso.remove(); carregarRTC(); };
    aviso.append(tentar);
    return;
  }
  aviso.remove();
  area.inert = false;

/* =====================================================================
   SISTEMA DE REFORMA TRIBUTÁRIA POR NCM — 2027
   Consulta de IBS, CBS e Imposto Seletivo + simulação de valores.
   Dados extraídos da planilha "Reforma Tributária por NCM 2027".
   ===================================================================== */
(function () {
  'use strict';

  const D = window.__DATA__;
  const $ = (s, c) => (c || document).querySelector(s);
  const $$ = (s, c) => Array.prototype.slice.call((c || document).querySelectorAll(s));

  /* ------------------------- Formatação ------------------------- */
  const nf2 = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const nf0 = new Intl.NumberFormat('pt-BR');
  const money = (v) => nf2.format(Number(v) || 0);
  const int = (v) => nf0.format(Number(v) || 0);
  const pct = (v, d) => (Number(v) * 100).toLocaleString('pt-BR', {
    minimumFractionDigits: 0,
    maximumFractionDigits: d === undefined ? 2 : d
  }) + '%';
  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const norm = (s) => String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

  function parseNum(v) {
    if (typeof v === 'number') return v;
    let s = String(v == null ? '' : v).replace(/[R$\s]/g, '');
    if (!s) return 0;
    if (s.indexOf(',') >= 0) s = s.replace(/\./g, '').replace(',', '.');
    else if (/^\d{1,3}(\.\d{3})+$/.test(s)) s = s.replace(/\./g, '');
    const n = parseFloat(s);
    return isFinite(n) ? n : 0;
  }

  function onlyDigits(s) { return String(s || '').replace(/\D/g, ''); }
  function fmtNcm(s) {
    const d = onlyDigits(s);
    if (d.length !== 8) return String(s || '').trim();
    return d.slice(0, 4) + '.' + d.slice(4, 6) + '.' + d.slice(6, 8);
  }

  /* ------------------------- Estado ------------------------- */
  const STORE = 'rt-ncm-2027-v1';
  const S = {
    view: 'painel',
    year: 2027,
    cbs: 0.104,
    ibs: 0.001,
    isOn: true,
    produtos: [],
    consultaNcm: null
  };

  function save() {
    try {
      localStorage.setItem(STORE, JSON.stringify({
        year: S.year, cbs: S.cbs, ibs: S.ibs, isOn: S.isOn, produtos: S.produtos
      }));
    } catch (e) { /* modo privado: segue sem salvar */ }
  }
  function load() {
    try {
      const raw = localStorage.getItem(STORE);
      if (!raw) return;
      const o = JSON.parse(raw);
      if (o && typeof o === 'object') {
        if (o.year) S.year = o.year;
        if (typeof o.cbs === 'number') S.cbs = o.cbs;
        if (typeof o.ibs === 'number') S.ibs = o.ibs;
        if (typeof o.isOn === 'boolean') S.isOn = o.isOn;
        if (Array.isArray(o.produtos)) S.produtos = o.produtos;
      }
    } catch (e) { /* ignora */ }
  }

  /* ------------------------- Base indexada ------------------------- */
  const ROWS = D.rows.map(function (r) {
    const o = {
      ncm: r[0], desc: r[1], cst: r[2], cc: r[3],
      trat: D.trat[r[4]] || '', redIbs: r[5], redCbs: r[6],
      cbsFixa: r[7], seg: D.seg[r[8]] || '', cond: r[9], outros: r[10],
      isSuj: !!r[11], isCod: r[12], isAliq: r[13], isObs: r[14],
      base: D.base[r[15]] || '', descFull: r[16], mono: !!r[17]
    };
    o.search = norm(o.ncm + ' ' + o.desc + ' ' + o.cc + ' ' + o.descFull + ' ' + o.trat) + ' ' + onlyDigits(o.ncm);
    return o;
  });
  const BY_NCM = new Map();
  ROWS.forEach(function (r) { BY_NCM.set(r.ncm, r); });
  const ROWS_NUM = ROWS.map(function (r) { return { r: r, n: onlyDigits(r.ncm) }; });

  const IS_BY_COD = {};
  D.is.forEach(function (x) { IS_BY_COD[x[0]] = x; });

  /* ------------------------- Regras de cálculo ------------------------- */
  // Para combustíveis monofásicos, o IBS é a alíquota padrão e a CBS é fixa por unidade.
  function aliqIbs(r) { return r.mono ? S.ibs : S.ibs * (1 - r.redIbs); }
  function aliqCbs(r) { return r.mono ? 0 : S.cbs * (1 - r.redCbs); }

  function taxaImportacao(cod) {
    const x = IS_BY_COD[cod];
    return x ? x[8] : 0;
  }

  function calc(r, valor, op, qtd) {
    const aI = aliqIbs(r), aC = aliqCbs(r);
    let aIs = 0;
    if (S.isOn && r.isSuj) {
      if (op === 'fabricante') aIs = r.isAliq || 0;
      else if (op === 'importacao') aIs = taxaImportacao(r.isCod);
    }
    const vIs = valor * aIs;
    const base = valor + vIs;
    const vIbs = base * aI;
    const vCbs = (r.cbsFixa != null && r.cbsFixa > 0) ? r.cbsFixa * (qtd || 1) : base * aC;
    const total = vIs + vIbs + vCbs;
    return {
      aI: aI, aC: aC, aIs: aIs, vIs: vIs, base: base,
      vIbs: vIbs, vCbs: vCbs, total: total,
      carga: valor > 0 ? total / valor : 0
    };
  }

  /* ------------------------- Rótulos / badges ------------------------- */
  function situacao(r) {
    if (r.mono) return { txt: 'Monofásico', cls: 'blue' };
    if (r.redIbs >= 0.999) return { txt: 'Zerado (100%)', cls: 'green' };
    if (r.redIbs >= 0.55 && r.redIbs <= 0.65) return { txt: 'Redução de 60%', cls: 'amber' };
    if (r.redIbs > 0) return { txt: 'Redução de ' + pct(r.redIbs, 0), cls: 'amber' };
    return { txt: 'Sem redução', cls: 'gray' };
  }
  function segBadge(seg) {
    if (seg === 'Lista oficial') return 'green';
    if (seg === 'Lista oficial – conferir condição') return 'amber';
    if (seg === 'Mapeamento próprio – conferir') return 'orange';
    return 'gray';
  }
  // Nome amigável: quando a descrição é só "Outros", usa o último nível da hierarquia
  function nomeCurto(r) {
    const d = String(r.desc || '').trim().replace(/\s*\((outros|outras)\)$/i, '');
    if (d.toLowerCase() === 'outros' && r.descFull && r.descFull.indexOf('>') >= 0) {
      const parts = r.descFull.split('>').map(function (x) { return x.trim(); }).filter(Boolean);
      if (parts.length) return parts[parts.length - 1];
    }
    return d;
  }
  const TRAT_SHORT = [
    ['integralmente', 'Regra geral'],
    ['medicamentos registrados na anvisa ou', 'Medicamentos'],
    ['alimentacao humana (anexo i)', 'Cesta básica (Anexo I)'],
    ['alimentos destinados ao consumo humano', 'Alimentos (Anexo VII)'],
    ['insumos agropecuarios', 'Insumos agropecuários (Anexo IX)'],
    ['produtos agropecuarios', 'In natura'],
    ['horticolas', 'Hortícolas e frutas (Anexo XV)'],
    ['dispositivos medicos (anexo iv)', 'Dispositivos médicos (Anexo IV)'],
    ['dispositivos medicos (anexo xii)', 'Dispositivos médicos (Anexo XII)'],
    ['soros ou vacinas', 'Soros e vacinas'],
    ['higiene pessoal', 'Higiene e limpeza (Anexo VIII)'],
    ['livros', 'Livros e periódicos'],
    ['acessibilidade', 'Acessibilidade (Anexo XIII)'],
    ['cobrada anteriormente', 'Combustíveis (já recolhido)'],
    ['monofasica', 'Combustíveis (monofásico)']
  ];
  function tratCurto(t) {
    const n = norm(t);
    for (let i = 0; i < TRAT_SHORT.length; i++) {
      if (n.indexOf(TRAT_SHORT[i][0]) >= 0) return TRAT_SHORT[i][1];
    }
    return t;
  }
  function segShort(seg) {
    if (seg === 'Lista oficial') return 'Oficial';
    if (seg === 'Lista oficial – conferir condição') return 'Conferir';
    if (seg === 'Mapeamento próprio – conferir') return 'Próprio';
    return 'Geral';
  }
  function badge(txt, cls) {
    return '<span class="badge ' + cls + '"><span class="bd"></span>' + esc(txt) + '</span>';
  }
  function shortTrat(r) {
    return situacao(r).txt;
  }
  // “Conferir” só quando existe outro cClassTrib realmente alternativo (não a regra geral 000001)
  function precisaConferir(r) {
    const o = String(r.outros || '').replace(/[\s,]/g, '');
    return !!o && o !== '000001';
  }

  /* ------------------------- UI util ------------------------- */
  let toastTimer = null;
  function toast(msg) {
    const t = $('#toast');
    t.innerHTML = '<div class="toast"><svg><use href="#i-check"/></svg>' + esc(msg) + '</div>';
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove('show'); }, 2600);
  }
  function copy(text, msg) {
    const done = function () { toast(msg || 'Copiado!'); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    } else { fallbackCopy(text); done(); }
  }
  function fallbackCopy(text) {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (e) { }
    document.body.removeChild(ta);
  }
  function download(filename, content, mime) {
    const blob = new Blob(['\uFEFF' + content], { type: mime || 'text/csv;charset=utf-8;' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 400);
  }
  function openModal(title, html) {
    $('#modalTitle').textContent = title;
    $('#modalBody').innerHTML = html;
    $('#modalBg').classList.add('open');
  }
  function closeModal() { $('#modalBg').classList.remove('open'); }
  $('#modalClose').addEventListener('click', closeModal);
  $('#modalBg').addEventListener('click', function (e) { if (e.target === this) closeModal(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeModal(); });

  /* ------------------------- Navegação ------------------------- */
  const TITLES = {
    painel: ['Painel', 'Panorama da reforma tributária por NCM'],
    consulta: ['Consulta por NCM', 'Tributação e simulação de valor'],
    produtos: ['Meus Produtos', 'Análise da sua lista de NCM'],
    tabela: ['Tabela NCM', 'Todos os códigos com filtros'],
    enquadramentos: ['Enquadramentos', 'Vínculos entre NCM e cClassTrib'],
    cclasstrib: ['cClassTrib', 'Tabela completa de classificação tributária'],
    seletivo: ['Imposto Seletivo', 'Alíquotas por categoria'],
    veiculos: ['Calculadora de Veículos', 'Imposto Seletivo por energia, potência e eficiência'],
    combustiveis: ['Combustíveis', 'CBS monofásica por litro ou quilo'],
    parametros: ['Parâmetros', 'Ano e alíquotas em uso'],
    leia: ['Leia-me e fontes', 'Critérios, pendências e fontes']
  };

  function go(view) {
    if (!TITLES[view]) view = 'painel';
    S.view = view;
    $$('.view').forEach(function (v) { v.classList.toggle('active', v.id === 'view-' + view); });
    $$('.nav-item').forEach(function (b) { b.classList.toggle('active', b.dataset.view === view); });
    $('#tbTitle').textContent = TITLES[view][0];
    $('#tbSub').textContent = TITLES[view][1];
    $('#sidebar').classList.remove('open');
    $('#sideOverlay').classList.remove('open');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  $$('.nav-item').forEach(function (b) {
    b.addEventListener('click', function () { go(b.dataset.view); });
  });
  document.addEventListener('click', function (e) {
    const g = e.target.closest('[data-goto]');
    if (g) go(g.dataset.goto);
  });
  $('#btnMenu').addEventListener('click', function () {
    $('#sidebar').classList.toggle('open');
    $('#sideOverlay').classList.toggle('open');
  });
  $('#sideOverlay').addEventListener('click', function () {
    $('#sidebar').classList.remove('open');
    $('#sideOverlay').classList.remove('open');
  });

  /* ------------------------- PAINEL ------------------------- */
  function renderPainel() {
    $('#heroNcm').textContent = int(D.meta.ncm);
    $('#hero100').textContent = int(D.meta.red100);
    $('#hero60').textContent = int(D.meta.red60);
    $('#heroIs').textContent = int(D.meta.isCount);
    $('#kpiCbs').textContent = pct(S.cbs, 1);
    $('#kpiIbs').textContent = pct(S.ibs, 1);
    $('#kpiCc').textContent = int(D.cc.length);
    $('#kpiComb').textContent = int(D.comb.length);
    $('#sideCount').textContent = int(ROWS.length) + ' códigos NCM';

    // distribuição por faixa de redução
    const buckets = [
      { l: 'Zerado (redução de 100%)', n: 0, c: '#1f9d6a' },
      { l: 'Redução de 60%', n: 0, c: '#d9912b' },
      { l: 'Monofásico / CBS fixa', n: 0, c: '#2f6fed' },
      { l: 'Sem redução', n: 0, c: '#8fa6bb' }
    ];
    ROWS.forEach(function (r) {
      if (r.mono) buckets[2].n++;
      else if (r.redIbs >= 0.999) buckets[0].n++;
      else if (r.redIbs >= 0.55 && r.redIbs <= 0.65) buckets[1].n++;
      else buckets[3].n++;
    });
    const max = Math.max.apply(null, buckets.map(function (b) { return b.n; }));
    $('#distTrat').innerHTML = buckets.map(function (b) {
      return '<div class="bar-row" style="grid-template-columns:1fr">' +
        '<div class="lbl"><span style="width:8px;height:8px;border-radius:2px;background:' + b.c + ';flex:0 0 8px"></span>' +
        '<span style="flex:1">' + esc(b.l) + '</span><b style="font-variant-numeric:tabular-nums">' + int(b.n) + '</b>' +
        '<span style="color:var(--muted-2);font-size:10.5px;width:44px;text-align:right">' + pct(b.n / ROWS.length, 1) + '</span></div>' +
        '<div class="bar-track"><div class="bar-fill" style="width:' + (b.n / max * 100) + '%;background:' + b.c + '"></div></div></div>';
    }).join('');

    const segs = [
      ['Lista oficial', 'green'],
      ['Lista oficial – conferir condição', 'amber'],
      ['Mapeamento próprio – conferir', 'orange'],
      ['Regra geral', 'gray']
    ];
    $('#distSeg').innerHTML = segs.map(function (s) {
      const n = ROWS.filter(function (r) { return r.seg === s[0]; }).length;
      return '<div class="bar-row" style="grid-template-columns:1fr">' +
        '<div class="lbl"><span style="flex:1">' + esc(s[0]) + '</span><b style="font-variant-numeric:tabular-nums">' + int(n) + '</b>' +
        '<span style="color:var(--muted-2);font-size:10.5px;width:44px;text-align:right">' + pct(n / ROWS.length, 1) + '</span></div>' +
        '<div class="bar-track"><div class="bar-fill" style="width:' + (n / ROWS.length * 100) + '%"></div></div></div>';
    }).join('');

    // top cClassTrib
    const map = {};
    ROWS.forEach(function (r) { map[r.cc] = (map[r.cc] || 0) + 1; });
    const top = Object.keys(map).map(function (k) { return { cc: k, n: map[k] }; })
      .sort(function (a, b) { return b.n - a.n; }).slice(0, 8);
    const maxTop = top.length ? top[0].n : 1;
    $('#topCc').innerHTML = top.map(function (t) {
      const info = D.cc.filter(function (x) { return x[2] === t.cc; })[0];
      return '<div class="bar-row"><div><div class="lbl"><span class="mono" style="font-size:11px;font-weight:700;color:var(--teal-d)">' + esc(t.cc) + '</span>' +
        '<span style="flex:1;font-size:11px">' + esc(info ? info[3] : '') + '</span></div>' +
        '<div class="bar-track"><div class="bar-fill" style="width:' + (t.n / maxTop * 100) + '%"></div></div></div>' +
        '<div class="val">' + int(t.n) + '</div></div>';
    }).join('');
  }

  /* ------------------------- CONSULTA ------------------------- */
  function emptyConsulta() {
    return '<div class="empty"><div class="e-ico"><svg><use href="#i-search"/></svg></div>' +
      '<h4>Digite um NCM para começar</h4>' +
      '<p>O resultado mostra o tratamento, as alíquotas efetivas de IBS e CBS, o Imposto Seletivo e a simulação em reais.</p>' +
      '<div class="chip-row" style="justify-content:center;margin-top:16px">' +
      ['2203.00.00', '0901.21.00', '8703.23.10', '2710.12.51'].map(function (c) {
        return '<button class="chip" data-ncm="' + c + '">' + c + '</button>';
      }).join('') + '</div></div>';
  }

  function renderConsulta(ncm, valor, op, qtd) {
    const box = $('#consultaResult');
    if (!ncm) { box.innerHTML = emptyConsulta(); bindChips(); return; }
    const r = BY_NCM.get(ncm);
    if (!r) {
      const d = onlyDigits(ncm).slice(0, 4);
      const sug = ROWS_NUM.filter(function (x) { return d && x.n.indexOf(d) === 0; }).slice(0, 8);
      box.innerHTML = '<div class="empty"><div class="e-ico" style="background:var(--red-l);color:var(--red)"><svg><use href="#i-alert"/></svg></div>' +
        '<h4>NCM ' + esc(ncm) + ' não encontrada</h4>' +
        '<p>Confira o código digitado. Ele deve ter 8 dígitos (4.2.2).</p>' +
        (sug.length ? '<div class="chip-row" style="justify-content:center;margin-top:16px">' +
          sug.map(function (x) { return '<button class="chip" data-ncm="' + esc(x.r.ncm) + '">' + esc(x.r.ncm) + ' · ' + esc(x.r.desc.slice(0, 26)) + '</button>'; }).join('') + '</div>' : '') +
        '</div>';
      bindChips(); return;
    }

    const c = calc(r, valor, op, qtd);
    const sit = situacao(r);
    const segCls = segBadge(r.seg);
    const opTxt = op === 'fabricante' ? 'Venda do fabricante/importador' : op === 'importacao' ? 'Importação' : 'Revenda';

    let html = '';
    html += '<div class="res-head"><div><div class="res-ncm">' + esc(r.ncm) + '</div>' +
      '<div class="res-desc">' + esc(r.descFull || r.desc) + '</div>' +
      '<div class="res-badges">' + badge(sit.txt, sit.cls) + badge(r.seg, segCls) +
      (r.isSuj ? badge('Sujeito ao IS', 'red') : badge('Sem IS', 'gray')) + '</div></div>' +
      '<div class="res-actions no-print">' +
      '<button class="btn btn-sm" id="btnAddProd"><svg><use href="#i-plus"/></svg> Adicionar</button>' +
      '<button class="btn btn-sm" id="btnCopyRes"><svg><use href="#i-copy"/></svg> Copiar</button>' +
      '<button class="btn btn-sm" id="btnVerTabela"><svg><use href="#i-table"/></svg> Ver na tabela</button>' +
      '</div></div>';

    html += '<div class="aliquotas">' +
      '<div class="alq"><div class="l">IBS efetivo</div><div class="v">' + pct(c.aI) + '</div><div class="s">Redução de ' + pct(r.redIbs, 0) + ' · padrão ' + pct(S.ibs) + '</div></div>' +
      '<div class="alq"><div class="l">CBS efetiva</div><div class="v">' + pct(c.aC) + '</div><div class="s">' + (r.mono ? 'CBS fixa por unidade' : 'Redução de ' + pct(r.redCbs, 0) + ' · padrão ' + pct(S.cbs)) + '</div></div>' +
      '<div class="alq hl"><div class="l">CBS + IBS</div><div class="v">' + pct(c.aI + c.aC) + '</div><div class="s">' + (r.cbsFixa != null && r.cbsFixa > 0 ? 'CBS fixa de R$ ' + money(r.cbsFixa) + '/' + (r.mono ? 'un.' : 'un.') : 'Sobre o valor da operação') + '</div></div>' +
      '</div>';

    html += '<div class="sim">' +
      '<div class="sim-row"><span class="k">Valor sem tributos</span><span class="v">R$ ' + money(valor) + '</span></div>' +
      (r.isSuj ? '<div class="sim-row"><span class="k">Imposto Seletivo (' + pct(c.aIs) + ') · ' + esc(opTxt) + '</span><span class="v">R$ ' + money(c.vIs) + '</span></div>' : '') +
      '<div class="sim-row"><span class="k">Base do IBS e da CBS</span><span class="v">R$ ' + money(c.base) + '</span></div>' +
      '<div class="sim-row"><span class="k">IBS (' + pct(c.aI) + ')</span><span class="v">R$ ' + money(c.vIbs) + '</span></div>' +
      '<div class="sim-row"><span class="k">CBS ' + (r.cbsFixa != null && r.cbsFixa > 0 ? '(fixa)' : '(' + pct(c.aC) + ')') + '</span><span class="v">R$ ' + money(c.vCbs) + '</span></div>' +
      '<div class="sim-total"><span class="k">Total de tributos</span><span class="v">R$ ' + money(c.total) + '<small>' + pct(c.carga) + ' do valor</small></span></div>' +
      (r.cbsFixa != null && r.cbsFixa > 0 ? '<div class="hint" style="margin-top:8px">CBS fixa calculada sobre ' + int(qtd || 1) + ' unidade(s).</div>' : '') +
      '</div>';

    if (r.cond) {
      html += '<div class="info-block warn"><h4>O que conferir</h4><p>' + esc(r.cond) + '</p></div>';
    }
    if (r.outros) {
      html += '<div class="info-block"><h4>Outros cClassTrib possíveis</h4><div class="chip-row">' +
        String(r.outros).split(',').map(function (x) { return '<span class="chip simple">' + esc(x.trim()) + '</span>'; }).join('') + '</div></div>';
    }
    html += '<div class="info-block"><h4>Base legal</h4><p>' + esc(r.base || '—') + '</p>' +
      (r.isObs ? '<p style="margin-top:8px"><b>IS:</b> ' + esc(r.isObs) + '</p>' : '') +
      (r.descFull && r.descFull !== r.desc ? '<p style="margin-top:8px;color:var(--muted)"><b>Hierarquia NCM:</b> ' + esc(r.descFull) + '</p>' : '') +
      '</div>';

    box.innerHTML = html;

    const add = $('#btnAddProd');
    if (add) add.addEventListener('click', function () {
      S.produtos.push({ ncm: r.ncm, valor: valor, nome: r.desc });
      save(); renderProdutos();
      toast('Produto adicionado à sua lista');
    });
    const cp = $('#btnCopyRes');
    if (cp) cp.addEventListener('click', function () {
      const txt = [
        'NCM: ' + r.ncm + ' — ' + (r.desc || ''),
        'Tratamento: ' + r.trat,
        'cClassTrib: ' + r.cc + ' | Segurança: ' + r.seg,
        'IBS efetivo: ' + pct(c.aI) + ' | CBS efetiva: ' + pct(c.aC) + ' | Total: ' + pct(c.aI + c.aC),
        'Valor: R$ ' + money(valor) + ' | IS: R$ ' + money(c.vIs) + ' | IBS: R$ ' + money(c.vIbs) + ' | CBS: R$ ' + money(c.vCbs),
        'Total de tributos: R$ ' + money(c.total) + ' (' + pct(c.carga) + ')',
        'Base legal: ' + (r.base || '—')
      ].join('\n');
      copy(txt, 'Resumo copiado');
    });
    const vt = $('#btnVerTabela');
    if (vt) vt.addEventListener('click', function () {
      $('#tblSearch').value = r.ncm;
      renderTabela();
      go('tabela');
    });
  }

  function bindChips() {
    $$('#consultaResult [data-ncm]').forEach(function (b) {
      b.addEventListener('click', function () {
        $('#ncmInput').value = b.dataset.ncm;
        consultar();
      });
    });
  }

  function consultar() {
    const ncm = fmtNcm($('#ncmInput').value);
    $('#ncmInput').value = ncm;
    const valor = parseNum($('#valorInput').value);
    const op = $('#opInput').value;
    const qtd = parseNum($('#qtdInput').value) || 1;
    const r = BY_NCM.get(ncm);
    $('#qtdWrap').style.display = (r && r.cbsFixa != null && r.cbsFixa > 0) ? 'block' : 'none';
    S.consultaNcm = ncm;
    renderConsulta(ncm, valor, op, qtd);
  }
  $('#btnConsultar').addEventListener('click', consultar);
  $('#ncmInput').addEventListener('keydown', function (e) { if (e.key === 'Enter') consultar(); });
  $('#valorInput').addEventListener('keydown', function (e) { if (e.key === 'Enter') consultar(); });
  $('#ncmInput').addEventListener('input', function () {
    const d = onlyDigits(this.value).slice(0, 8);
    if (d.length === 8) this.value = fmtNcm(d);
  });

  // exemplos
  const EXEMPLOS = ['2203.00.00', '0901.21.00', '1905.90.10', '8703.23.10', '2710.12.51', '3004.90.99', '3306.10.00'];
  $('#exemplos').innerHTML = EXEMPLOS.map(function (c) { return '<button class="chip" data-ex="' + c + '">' + c + '</button>'; }).join('');
  $$('#exemplos [data-ex]').forEach(function (b) {
    b.addEventListener('click', function () {
      $('#ncmInput').value = b.dataset.ex;
      consultar();
    });
  });

  /* ------------------------- MEUS PRODUTOS ------------------------- */
  function parseLista(texto) {
    const linhas = String(texto || '').split(/\r?\n/);
    const out = [];
    linhas.forEach(function (linha) {
      const l = linha.trim();
      if (!l) return;
      const codes = l.match(/\d{4}\.?\d{2}\.?\d{2}/g);
      if (codes && codes.length > 1) {
        codes.forEach(function (c) { out.push({ ncm: fmtNcm(c), valor: null, nome: '' }); });
        return;
      }
      let partes = l.split(/[;\t]/).map(function (x) { return x.trim(); }).filter(function (x) { return x !== ''; });
      let ncmRaw = (codes && codes[0]) || partes[0];
      let resto = partes.slice(1);
      if (codes && codes[0] && partes[0].indexOf(codes[0]) === 0) resto = partes.slice(1);
      let valor = null, nome = '';
      resto.forEach(function (p) {
        if (valor === null && /^R?\$?\s*[\d.]+(,\d+)?$/.test(p.replace(/\s/g, ''))) valor = parseNum(p);
        else if (!nome && !/^R?\$?[\d.,]+$/.test(p)) nome = p;
      });
      out.push({ ncm: fmtNcm(ncmRaw), valor: valor, nome: nome });
    });
    return out.slice(0, 1000);
  }

  function analisarProdutos() {
    const texto = $('#prodText').value;
    const padrao = parseNum($('#prodValor').value);
    const itens = parseLista(texto).map(function (it) {
      return { ncm: it.ncm, nome: it.nome, valor: it.valor == null ? padrao : it.valor };
    });
    S.produtos = itens;
    save();
    renderProdutos();
    if (itens.length) toast(itens.length + ' produto(s) analisado(s)');
  }

  function renderProdutos() {
    const tbody = $('#prodTable tbody');
    const arr = S.produtos || [];
    let zer = 0, sess = 0, sem = 0, nao = 0, temIs = 0, soma = 0;

    if (!arr.length) {
      tbody.innerHTML = '<tr><td colspan="10"><div class="empty" style="padding:36px 20px"><div class="e-ico"><svg><use href="#i-box"/></svg></div><h4>Nenhum produto analisado</h4><p>Cole sua lista de NCM ao lado e clique em <b>Analisar lista</b>.</p></div></td></tr>';
      $('#prodSummary').innerHTML = '';
      $('#prodCount').textContent = 'Nenhum produto analisado';
      $('#prodFoot').textContent = '—';
      return;
    }

    const html = arr.map(function (it, idx) {
      const r = BY_NCM.get(it.ncm);
      if (!r) {
        nao++;
        return '<tr><td class="mono">' + esc(it.ncm) + '</td><td class="muted">—</td><td class="num">R$ ' + money(it.valor) + '</td>' +
          '<td><span class="badge red"><span class="bd"></span>Não encontrada</span></td><td>—</td><td class="num">—</td><td class="num">—</td><td>—</td><td>—</td><td>—</td></tr>';
      }
      const c = calc(r, it.valor, 'fabricante', 1);
      const sit = situacao(r);
      if (r.isSuj) temIs++;
      soma += c.total;
      return '<tr class="clickable" data-row="' + idx + '">' +
        '<td class="mono">' + esc(r.ncm) + '</td>' +
        '<td class="desc-cell" title="' + esc(r.descFull || r.desc) + '">' + esc(nomeCurto(r)) + '</td>' +
        '<td class="num">R$ ' + money(it.valor) + '</td>' +
        '<td>' + badge(sit.txt, sit.cls) + '</td>' +
        '<td>' + (precisaConferir(r) ? '<span class="badge amber"><span class="bd"></span>Conferir</span>' : '<span class="muted">–</span>') + '</td>' +
        '<td class="num">' + pct(c.aI + c.aC) + '</td>' +
        '<td class="num">R$ ' + money(c.vIbs + c.vCbs) + '</td>' +
        '<td class="mono">' + esc(r.cc) + '</td>' +
        '<td title="' + esc(r.seg) + '"><span class="badge ' + segBadge(r.seg) + '"><span class="bd"></span>' + esc(segShort(r.seg)) + '</span></td>' +
        '<td>' + (r.isSuj ? badge('Sim', 'red') : '<span class="muted">Não</span>') + '</td></tr>';
    }).join('');

    // recalcula os contadores corretamente
    zer = 0; sess = 0; sem = 0; temIs = 0; soma = 0;
    arr.forEach(function (it) {
      const r = BY_NCM.get(it.ncm);
      if (!r) return;
      if (r.mono) { /* monofásico entra em sem redução */ }
      if (!r.mono && r.redIbs >= 0.999) zer++;
      else if (!r.mono && r.redIbs >= 0.55 && r.redIbs <= 0.65) sess++;
      else sem++;
      if (r.isSuj) temIs++;
      soma += calc(r, it.valor, 'fabricante', 1).total;
    });

    tbody.innerHTML = html;
    $('#prodCount').textContent = arr.length + ' produto(s) na lista';
    $('#prodFoot').innerHTML = 'Total estimado de tributos: <b>R$ ' + money(soma) + '</b>';
    $('#prodSummary').innerHTML = [
      ['#1f9d6a', 'Zerados', zer],
      ['#d9912b', 'Redução 60%', sess],
      ['#8fa6bb', 'Sem redução', sem],
      ['#d84a4a', 'Não encontrados', nao],
      ['#de7a2c', 'Com IS', temIs]
    ].map(function (x) {
      return '<div class="sum-chip"><span class="d" style="background:' + x[0] + '"></span>' + x[1] + ' <b>' + int(x[2]) + '</b></div>';
    }).join('');

    $$('#prodTable tbody tr[data-row]').forEach(function (tr) {
      tr.addEventListener('click', function () {
        const it = arr[Number(tr.dataset.row)];
        const r = BY_NCM.get(it.ncm);
        if (!r) return;
        const c = calc(r, it.valor, 'fabricante', 1);
        openModal('NCM ' + r.ncm, detalheHtml(r, c, it.valor));
      });
    });
  }

  function detalheHtml(r, c, valor) {
    return '<div class="res-desc" style="margin-bottom:14px">' + esc(r.descFull || r.desc) + '</div>' +
      '<div class="flex wrap" style="gap:6px;margin-bottom:14px">' + badge(situacao(r).txt, situacao(r).cls) + badge(r.seg, segBadge(r.seg)) + badge('cClassTrib ' + r.cc, 'blue') + '</div>' +
      '<dl class="kv">' +
      '<dt>Tratamento</dt><dd>' + esc(r.trat) + '</dd>' +
      '<dt>Redução IBS / CBS</dt><dd>' + pct(r.redIbs, 0) + ' / ' + pct(r.redCbs, 0) + '</dd>' +
      '<dt>IBS efetivo</dt><dd>' + pct(c.aI) + '</dd>' +
      '<dt>CBS efetiva</dt><dd>' + pct(c.aC) + '</dd>' +
      '<dt>Valor informado</dt><dd>R$ ' + money(valor) + '</dd>' +
      '<dt>Imposto Seletivo</dt><dd>' + (r.isSuj ? pct(c.aIs) + ' — R$ ' + money(c.vIs) : 'Não sujeito') + '</dd>' +
      '<dt>Total de tributos</dt><dd><b>R$ ' + money(c.total) + '</b> (' + pct(c.carga) + ')</dd>' +
      '<dt>Base legal</dt><dd>' + esc(r.base || '—') + '</dd>' +
      (r.cond ? '<dt>O que conferir</dt><dd>' + esc(r.cond) + '</dd>' : '') +
      (precisaConferir(r) ? '<dt>Outros cClassTrib</dt><dd>' + esc(r.outros) + '</dd>' : '') +
      (r.isObs ? '<dt>IS — observações</dt><dd>' + esc(r.isObs) + '</dd>' : '') +
      '</dl>';
  }

  $('#btnAnalisar').addEventListener('click', analisarProdutos);
  $('#btnLimparProd').addEventListener('click', function () {
    $('#prodText').value = '';
    S.produtos = []; save(); renderProdutos();
    toast('Lista limpa');
  });
  $('#btnExemploProd').addEventListener('click', function () {
    $('#prodText').value = '1905.40.00;Torrada;1000\n1905.90.10;Pão de forma;1000\n1905.90.90;Pão francês;1000\n0901.21.00;Café torrado;1000\n3306.10.00;Pasta de dente;1000\n3305.10.00;Xampu;1000';
    $('#prodValor').value = '1.000,00';
    analisarProdutos();
  });
  $('#btnExportProd').addEventListener('click', function () {
    if (!S.produtos.length) { toast('Nada para exportar'); return; }
    const linhas = ['NCM;Produto;Valor R$;Situação;Conferir?;CBS+IBS %;CBS+IBS R$;cClassTrib;Segurança;IS?;Base legal'];
    S.produtos.forEach(function (it) {
      const r = BY_NCM.get(it.ncm);
      if (!r) { linhas.push([it.ncm, it.nome || '', money(it.valor).replace('.', ','), 'Não encontrada', '', '', '', '', '', '', ''].join(';')); return; }
      const c = calc(r, it.valor, 'fabricante', 1);
      linhas.push([
        r.ncm, (it.nome || r.desc).replace(/;/g, ','), money(it.valor).replace('.', ','),
        situacao(r).txt, precisaConferir(r) ? 'Conferir' : '–', pct(c.aI + c.aC), money(c.vIbs + c.vCbs).replace('.', ','),
        r.cc, r.seg, r.isSuj ? 'Sim' : 'Não', (r.base || '').replace(/;/g, ',')
      ].join(';'));
    });
    download('meus-produtos-ncm-2027.csv', linhas.join('\r\n'));
    toast('CSV exportado');
  });

  /* ------------------------- TABELA NCM ------------------------- */
  const TBL = { page: 1, per: 40, list: ROWS };

  function renderTabela() {
    const q = norm($('#tblSearch').value);
    const ft = $('#fTrat').value;
    const fr = $('#fRed').value;
    const fi = $('#fIs').value;
    const fs = $('#fSeg').value;

    TBL.list = ROWS.filter(function (r) {
      if (q && r.search.indexOf(q) < 0) return false;
      if (ft && r.trat !== ft) return false;
      if (fr === '100' && !(r.redIbs >= 0.999)) return false;
      if (fr === '60' && !(r.redIbs >= 0.55 && r.redIbs <= 0.65)) return false;
      if (fr === '0' && !(r.redIbs === 0)) return false;
      if (fi === '1' && !r.isSuj) return false;
      if (fi === '0' && r.isSuj) return false;
      if (fs && r.seg !== fs) return false;
      return true;
    });

    const total = TBL.list.length;
    const pages = Math.max(1, Math.ceil(total / TBL.per));
    if (TBL.page > pages) TBL.page = pages;
    const start = (TBL.page - 1) * TBL.per;
    const slice = TBL.list.slice(start, start + TBL.per);

    $('#tblTable tbody').innerHTML = slice.map(function (r) {
      const c = calc(r, 1000, 'fabricante', 1);
      return '<tr class="clickable" data-ncm="' + esc(r.ncm) + '">' +
        '<td class="mono">' + esc(r.ncm) + '</td>' +
        '<td class="desc-cell" title="' + esc(r.descFull || r.desc) + '">' + esc(nomeCurto(r)) + '</td>' +
        '<td class="mono">' + esc(r.cc) + '</td>' +
        '<td>' + badge(situacao(r).txt, situacao(r).cls) + '</td>' +
        '<td class="num">' + pct(c.aI + c.aC) + '</td>' +
        '<td title="' + esc(r.seg) + '"><span class="badge ' + segBadge(r.seg) + '"><span class="bd"></span>' + esc(segShort(r.seg)) + '</span></td>' +
        '<td>' + (r.isSuj ? '<span class="badge red"><span class="bd"></span>Sim</span>' : '<span class="muted">Não</span>') + '</td>' +
        '<td class="num">R$ ' + money(c.vIbs + c.vCbs) + '</td></tr>';
    }).join('') || '<tr><td colspan="8"><div class="empty" style="padding:30px"><h4>Nenhum código encontrado</h4><p>Ajuste a busca ou os filtros.</p></div></td></tr>';

    $('#tblCount').textContent = int(total) + ' código(s) encontrado(s)';
    $('#tblFoot').textContent = total ? ('Mostrando ' + int(start + 1) + '–' + int(Math.min(start + TBL.per, total)) + ' de ' + int(total)) : '—';
    pager($('#tblPager'), TBL.page, pages, function (p) { TBL.page = p; renderTabela(); });

    $$('#tblTable tbody tr[data-ncm]').forEach(function (tr) {
      tr.addEventListener('click', function () {
        $('#ncmInput').value = tr.dataset.ncm;
        consultar();
        go('consulta');
      });
    });
  }

  ['#tblSearch', '#fTrat', '#fRed', '#fIs', '#fSeg'].forEach(function (sel) {
    $(sel).addEventListener('input', function () { TBL.page = 1; renderTabela(); });
    $(sel).addEventListener('change', function () { TBL.page = 1; renderTabela(); });
  });
  $('#btnLimparFiltros').addEventListener('click', function () {
    $('#tblSearch').value = ''; $('#fTrat').value = ''; $('#fRed').value = ''; $('#fIs').value = ''; $('#fSeg').value = '';
    TBL.page = 1; renderTabela();
  });

  function pager(el, page, pages, onGo) {
    if (pages <= 1) { el.innerHTML = ''; return; }
    let btns = [];
    btns.push('<button data-p="' + (page - 1) + '" ' + (page === 1 ? 'disabled' : '') + '>‹</button>');
    let ini = Math.max(1, page - 2), fim = Math.min(pages, ini + 4);
    ini = Math.max(1, fim - 4);
    if (ini > 1) btns.push('<button data-p="1">1</button>' + (ini > 2 ? '<span style="padding:0 3px;color:#9fb4c7">…</span>' : ''));
    for (let i = ini; i <= fim; i++) btns.push('<button data-p="' + i + '" class="' + (i === page ? 'on' : '') + '">' + i + '</button>');
    if (fim < pages) btns.push((fim < pages - 1 ? '<span style="padding:0 3px;color:#9fb4c7">…</span>' : '') + '<button data-p="' + pages + '">' + pages + '</button>');
    btns.push('<button data-p="' + (page + 1) + '" ' + (page === pages ? 'disabled' : '') + '>›</button>');
    el.innerHTML = btns.join('');
    $$('button[data-p]', el).forEach(function (b) {
      b.addEventListener('click', function () { if (!b.disabled) onGo(Number(b.dataset.p)); });
    });
  }

  /* ------------------------- ENQUADRAMENTOS ------------------------- */
  const ENQ = { page: 1, per: 40, list: [] };
  const ENQ_ROWS = D.enq.map(function (r) {
    return {
      ncm: r[0], desc: r[1], cc: r[2], trat: D.trat[r[3]] || '', redIbs: r[4], redCbs: r[5],
      sit: r[6], produto: r[7], cond: r[8], exc: r[9], base: D.base[r[10]] || '', origem: r[11],
      search: norm(r[0] + ' ' + r[1] + ' ' + r[2] + ' ' + (D.trat[r[3]] || '') + ' ' + r[7] + ' ' + r[8] + ' ' + r[9] + ' ' + r[11]) + ' ' + onlyDigits(r[0])
    };
  });

  function renderEnq() {
    const q = norm($('#enqSearch').value);
    const sit = $('#enqSit').value;
    const orig = $('#enqOrig').value;
    ENQ.list = ENQ_ROWS.filter(function (r) {
      if (q && r.search.indexOf(q) < 0) return false;
      if (sit && r.sit !== sit) return false;
      if (orig && r.origem !== orig) return false;
      return true;
    });
    const total = ENQ.list.length;
    const pages = Math.max(1, Math.ceil(total / ENQ.per));
    if (ENQ.page > pages) ENQ.page = pages;
    const start = (ENQ.page - 1) * ENQ.per;
    const slice = ENQ.list.slice(start, start + ENQ.per);

    $('#enqTable tbody').innerHTML = slice.map(function (r) {
      const cond = [r.cond, r.exc].filter(Boolean).join(' · ');
      return '<tr>' +
        '<td class="mono"><a href="#" data-ncm="' + esc(r.ncm) + '">' + esc(r.ncm) + '</a></td>' +
        '<td class="desc-cell" title="' + esc(r.descFull || r.desc) + '">' + esc(nomeCurto(r)) + '</td>' +
        '<td class="mono">' + esc(r.cc) + '</td>' +
        '<td class="desc-cell" title="' + esc(r.trat) + '">' + esc(tratCurto(r.trat)) + '</td>' +
        '<td class="num">' + pct(r.redIbs, 0) + ' / ' + pct(r.redCbs, 0) + '</td>' +
        '<td><span class="badge ' + (r.sit === 'Permitido' ? 'green' : 'amber') + '"><span class="bd"></span>' + esc(r.sit) + '</span></td>' +
        '<td class="desc-cell" title="' + esc(cond) + '">' + (cond ? esc(cond) : '<span class="muted">—</span>') + '</td>' +
        '<td class="tiny muted" title="' + esc(r.base) + '">' + esc(r.base) + '</td></tr>';
    }).join('') || '<tr><td colspan="8"><div class="empty" style="padding:30px"><h4>Nenhum vínculo encontrado</h4><p>Ajuste a busca.</p></div></td></tr>';

    $('#enqCount').textContent = int(total) + ' vínculo(s)';
    $('#enqFoot').textContent = total ? ('Mostrando ' + int(start + 1) + '–' + int(Math.min(start + ENQ.per, total)) + ' de ' + int(total)) : '—';
    pager($('#enqPager'), ENQ.page, pages, function (p) { ENQ.page = p; renderEnq(); });
    $$('#enqTable [data-ncm]').forEach(function (a) {
      a.addEventListener('click', function (e) {
        e.preventDefault();
        $('#ncmInput').value = a.dataset.ncm; consultar(); go('consulta');
      });
    });
  }
  $('#enqSearch').addEventListener('input', function () { ENQ.page = 1; renderEnq(); });
  $('#enqSit').addEventListener('change', function () { ENQ.page = 1; renderEnq(); });
  $('#enqOrig').addEventListener('change', function () { ENQ.page = 1; renderEnq(); });

  /* ------------------------- cClassTrib ------------------------- */
  const CC = { page: 1, per: 30, list: [] };
  function renderCC() {
    const q = norm($('#ccSearch').value);
    const cst = $('#ccCst').value;
    CC.list = D.cc.filter(function (r) {
      if (cst && r[0] !== cst) return false;
      if (q && (norm(r[0] + ' ' + r[1] + ' ' + r[2] + ' ' + r[3] + ' ' + r[4] + ' ' + r[7]) + ' ' + onlyDigits(r[0]) + ' ' + onlyDigits(r[2])).indexOf(q) < 0) return false;
      return true;
    });
    const total = CC.list.length;
    const pages = Math.max(1, Math.ceil(total / CC.per));
    if (CC.page > pages) CC.page = pages;
    const start = (CC.page - 1) * CC.per;
    const slice = CC.list.slice(start, start + CC.per);

    $('#ccTable tbody').innerHTML = slice.map(function (r) {
      return '<tr>' +
        '<td class="mono">' + esc(r[0]) + '</td>' +
        '<td class="mono"><b>' + esc(r[2]) + '</b></td>' +
        '<td class="desc-cell" title="' + esc(r[4]) + '"><b style="font-weight:600">' + esc(r[3]) + '</b>' +
          (r[12] ? '<br>Fim de vigência em ' + esc(r[12].split('-').reverse().join('/')) : '') + '</td>' +
        '<td class="num">' + pct(r[5], 0) + ' / ' + pct(r[6], 0) + '</td>' +
        '<td class="tiny muted">' + esc(r[7]) + '</td>' +
        '<td>' + (r[8] === 'Sim' ? '✓' : '') + '</td>' +
        '<td>' + (r[9] === 'Sim' ? '✓' : '') + '</td>' +
        '<td>' + (r[10] === 'Sim' ? '✓' : '') + '</td>' +
        '<td>' + (r[11] === 'Sim' ? '✓' : '') + '</td>' +
        '<td>' + (r[13] ? '<a class="btn btn-sm" style="height:26px;padding:0 8px" href="' + esc(r[13]) + '" target="_blank" rel="noopener"><svg style="width:12px;height:12px"><use href="#i-external"/></svg></a>' : '—') + '</td></tr>';
    }).join('') || '<tr><td colspan="10"><div class="empty" style="padding:30px"><h4>Nenhum código encontrado</h4></div></td></tr>';

    $('#ccCount').textContent = int(total) + ' código(s)';
    $('#ccFoot').textContent = total ? ('Mostrando ' + int(start + 1) + '–' + int(Math.min(start + CC.per, total)) + ' de ' + int(total)) : '—';
    pager($('#ccPager'), CC.page, pages, function (p) { CC.page = p; renderCC(); });
  }
  $('#ccSearch').addEventListener('input', function () { CC.page = 1; renderCC(); });
  $('#ccCst').addEventListener('change', function () { CC.page = 1; renderCC(); });

  /* ------------------------- IMPOSTO SELETIVO ------------------------- */
  function renderIS() {
    $('#isTable tbody').innerHTML = D.is.map(function (r) {
      return '<tr>' +
        '<td class="mono"><b>' + esc(r[0]) + '</b></td>' +
        '<td class="desc-cell" title="' + esc(r[1]) + '">' + esc(r[1]) + '</td>' +
        '<td class="mono tiny" title="' + esc(r[2]) + '">' + esc(r[2]) + '</td>' +
        '<td class="num">' + pct(r[3]) + '</td>' +
        '<td class="num">' + (r[4] ? r[4].toLocaleString('pt-BR') : '—') + '</td>' +
        '<td class="num"><b>' + pct(r[5]) + '</b></td>' +
        '<td class="num">' + (r[6] ? 'R$ ' + money(parseNum(r[6])) : '—') + '</td>' +
        '<td class="num">' + pct(r[8]) + '</td></tr>';
    }).join('');
  }

  /* ------------------------- VEÍCULOS ------------------------- */
  const VTIPOS = {
    passageiros: { base: 0.063, col: 2, nome: 'Passageiros (87.03)' },
    picapes: { base: 0.039, col: 3, nome: 'Picapes e carga leve (87.04)' }
  };
  const VCRIT = ['1. Energia e propulsão', '2. Eficiência energética', '3. Potência', '4. Segurança e assistência à direção', '5. Reciclabilidade'];

  function buildVeic() {
    const box = $('#vCriteria');
    const tipo = $('#vTipo').value;
    const col = VTIPOS[tipo].col;
    const padrao = tipo === 'picapes'
      ? ['Flex-fuel', 'Não atende aos itens 2 e 3', 'Até 105 kW', 'Não atende ao item 2 do Anexo IV', 'Não atende aos itens 17 e 18']
      : ['Flex-fuel', 'Não atende aos itens 2 e 3', 'Até 85 kW', 'Não atende ao item 2 do Anexo IV', 'Não atende aos itens 17 e 18'];
    box.innerHTML = VCRIT.map(function (crit, i) {
      const ops = D.veic.filter(function (x) { return x[0] === crit; });
      return '<div class="field"><label>' + esc(crit.replace(/^\d\. /, '')) + '</label><select class="select v-crit" data-i="' + i + '">' +
        ops.map(function (o) {
          const aj = o[col];
          const sinal = aj > 0 ? '+' : '';
          return '<option value="' + esc(o[1]) + '" data-aj="' + aj + '"' + (o[1] === padrao[i] ? ' selected' : '') + '>' + esc(o[1]) + ' (' + sinal + (aj * 100).toLocaleString('pt-BR', { maximumFractionDigits: 2 }) + ' p.p.)</option>';
        }).join('') + '</select></div>';
    }).join('');
    $$('.v-crit').forEach(function (s) { s.addEventListener('change', calcVeic); });
  }

  function calcVeic() {
    const tipo = $('#vTipo').value;
    const col = VTIPOS[tipo].col;
    let soma = 0;
    const detalhes = [];
    $$('.v-crit').forEach(function (s) {
      const op = s.options[s.selectedIndex];
      if (!op) return;
      const aj = Number(op.dataset.aj) || 0;
      soma += aj;
      detalhes.push([s.previousElementSibling ? s.previousElementSibling.textContent : '', op.textContent.replace(/\s*\(.*\)$/, ''), aj]);
    });
    const inicial = VTIPOS[tipo].base + soma;
    const imp = $('#vImportado').value === '1';
    const fatorImp = imp ? 1.17 : 1;
    const fator = IS_BY_COD[tipo === 'passageiros' ? 'IS10' : 'IS11'][4];
    const final = inicial * fator * fatorImp;
    const valor = parseNum($('#vValor').value);

    $('#veicResult').innerHTML =
      '<div class="card-pad">' +
      '<div class="sim-row"><span class="k">Alíquota-base (' + esc(VTIPOS[tipo].nome) + ')</span><span class="v">' + pct(VTIPOS[tipo].base) + '</span></div>' +
      '<div class="sim-row"><span class="k">Soma dos ajustes</span><span class="v">' + (soma >= 0 ? '+' : '') + pct(soma) + '</span></div>' +
      '<div class="sim-row"><span class="k">Alíquota inicial</span><span class="v">' + pct(inicial) + '</span></div>' +
      '<div class="sim-row"><span class="k">Fator de conversão</span><span class="v">' + fator.toLocaleString('pt-BR') + '</span></div>' +
      '<div class="sim-row"><span class="k">Fator de importação</span><span class="v">' + (imp ? '1,17' : '1,00') + '</span></div>' +
      '<div class="sim-total"><span class="k">Alíquota final do IS</span><span class="v">' + pct(final) + '</span></div>' +
      '<div class="sim-row" style="margin-top:10px"><span class="k">IS sobre R$ ' + money(valor) + '</span><span class="v">R$ ' + money(valor * final) + '</span></div>' +
      '<div class="hint" style="margin-top:10px">Caminhão com PBT igual ou superior a 3.500 kg não paga IS. Veículos para PcD, TEA, taxistas e versão sustentável podem ter alíquota zero.</div>' +
      '</div>';

    $('#veicTable tbody').innerHTML = D.veic.map(function (r) {
      const a1 = r[2] * 100, a2 = r[3] * 100;
      const f = function (v) { return (v > 0 ? '+' : '') + v.toLocaleString('pt-BR', { maximumFractionDigits: 2 }) + ' p.p.'; };
      return '<tr><td class="tiny">' + esc(r[0]) + '</td><td>' + esc(r[1]) + '</td><td class="num">' + f(a1) + '</td><td class="num">' + f(a2) + '</td></tr>';
    }).join('');
  }
  $('#vTipo').addEventListener('change', function () { buildVeic(); calcVeic(); });
  $('#vImportado').addEventListener('change', calcVeic);
  $('#vValor').addEventListener('input', calcVeic);

  /* ------------------------- COMBUSTÍVEIS ------------------------- */
  function renderComb() {
    $('#combSel').innerHTML = D.comb.map(function (r, i) {
      return '<option value="' + i + '">' + esc(r[0]) + ' — ' + esc(r[2]) + '</option>';
    }).join('');
    $('#combTable tbody').innerHTML = D.comb.map(function (r) {
      return '<tr><td><b>' + esc(r[0]) + '</b></td><td class="mono tiny">' + esc(r[1]) + '</td><td>' + esc(r[2]) + '</td>' +
        '<td class="num">R$ ' + money(r[3]) + '</td><td class="num"><b>R$ ' + money(r[4]) + '</b></td><td class="num">' + pct(r[5], 1) + '</td></tr>';
    }).join('');
    calcComb();
  }
  function calcComb() {
    const r = D.comb[Number($('#combSel').value) || 0];
    if (!r) return;
    const qtd = parseNum($('#combQtd').value);
    const valor = parseNum($('#combValor').value);
    const cbs1 = r[3] * qtd, cbs2 = r[4] * qtd, ibs = S.ibs * valor;
    $('#combResult').innerHTML = '<div class="card-pad">' +
      '<div class="sim-row"><span class="k">' + esc(r[0]) + ' · ' + int(qtd) + ' ' + esc(r[2]) + '</span><span class="v"></span></div>' +
      '<div class="sim-row"><span class="k">CBS de 08/01 a 28/02/2027 (R$ ' + money(r[3]) + '/' + esc(r[2]) + ')</span><span class="v">R$ ' + money(cbs1) + '</span></div>' +
      '<div class="sim-row"><span class="k">CBS a partir de 01/03/2027 (R$ ' + money(r[4]) + '/' + esc(r[2]) + ')</span><span class="v">R$ ' + money(cbs2) + '</span></div>' +
      '<div class="sim-row"><span class="k">IBS (' + pct(S.ibs) + ' sobre R$ ' + money(valor) + ')</span><span class="v">R$ ' + money(ibs) + '</span></div>' +
      '<div class="sim-total"><span class="k">Total a partir de 01/03/2027</span><span class="v">R$ ' + money(cbs2 + ibs) + '</span></div>' +
      (r[6] ? '<div class="hint" style="margin-top:10px">' + esc(r[6]) + '</div>' : '') +
      '</div>';
  }
  $('#combSel').addEventListener('change', calcComb);
  $('#combQtd').addEventListener('input', calcComb);
  $('#combValor').addEventListener('input', calcComb);
  $('#btnComb').addEventListener('click', calcComb);

  /* ------------------------- PARÂMETROS ------------------------- */
  const TRANSICAO = [
    ['2028', 'A fixar, menos 0,1 ponto', '0,1%', '100% das alíquotas', 'CBS de 2028 ainda não fixada pelo Senado.']
  ];
  function renderParametros() {
    $('#pAno').value = String(S.year);
    $('#pCbs').value = (S.cbs * 100).toLocaleString('pt-BR', { maximumFractionDigits: 2 });
    $('#pIbs').value = (S.ibs * 100).toLocaleString('pt-BR', { maximumFractionDigits: 2 });
    $('#pIs').value = S.isOn ? '1' : '0';
    $('#yearChip').textContent = String(S.year);
    const rows = TRANSICAO.concat([
      ['2029', 'A fixar', 'A fixar (transição: 10%)', '90%', 'O IBS substitui ICMS e ISS gradualmente.'],
      ['2030', 'A fixar', 'A fixar (transição: 20%)', '80%', ''],
      ['2031', 'A fixar', 'A fixar (transição: 30%)', '70%', ''],
      ['2032', 'A fixar', 'A fixar (transição: 40%)', '60%', ''],
      ['2033', 'A fixar', 'A fixar (alíquota cheia)', 'Extintos', 'Modelo definitivo.']
    ]);
    $('#transicaoBody').innerHTML = rows.map(function (r) {
      return '<tr><td class="mono">' + r[0] + '</td><td>' + r[1] + '</td><td>' + r[2] + '</td><td>' + r[3] + '</td><td class="tiny muted">' + r[4] + '</td></tr>';
    }).join('');
  }
  $('#pAno').addEventListener('change', function () {
    if (this.value === '2026') { $('#pCbs').value = '0,9'; $('#pIbs').value = '0,1'; $('#pIs').value = '0'; }
    else { $('#pCbs').value = '10,4'; $('#pIbs').value = '0,1'; $('#pIs').value = '1'; }
  });
  $('#btnSalvarParam').addEventListener('click', function () {
    S.year = Number($('#pAno').value) || 2027;
    S.cbs = parseNum($('#pCbs').value) / 100;
    S.ibs = parseNum($('#pIbs').value) / 100;
    S.isOn = $('#pIs').value === '1';
    save();
    renderAll();
    toast('Parâmetros aplicados');
  });
  $('#btnResetParam').addEventListener('click', function () {
    S.year = 2027; S.cbs = 0.104; S.ibs = 0.001; S.isOn = true;
    save(); renderParametros(); renderAll();
    toast('Padrão de 2027 restaurado');
  });

  /* ------------------------- FONTES ------------------------- */
  const FONTES = [
    ['NCM — Portal Único do Comércio Exterior', 'https://portalunico.siscomex.gov.br/classif/api/publico/nomenclatura/download/json'],
    ['cClassTrib e anexos — Portal DF-e (SVRS)', 'https://dfe-portal.svrs.rs.gov.br/CFF/ClassificacaoTributaria'],
    ['LC 214/2025 (compilada)', 'https://www.planalto.gov.br/ccivil_03/leis/lcp/lcp214.htm'],
    ['Decreto 12.955/2026 (CBS)', 'https://www.planalto.gov.br/ccivil_03/_ato2023-2026/2026/decreto/d12955.htm'],
    ['MP 1.399/2026 (Imposto Seletivo)', 'https://www.planalto.gov.br/ccivil_03/_ato2023-2026/2026/mpv/mpv1399.htm'],
    ['CBS de 10,5% — Senado Federal', 'https://www12.senado.leg.br/noticias/materias/2026/12/09/senado-aprova-resolucao-com-aliquota-da-cbs'],
    ['Portaria MF nº 3.543/2026', 'https://atlaspublico.com.br/regulacao/dou/portaria-mf-n-3543-2026'],
    ['Portaria MF nº 3.074/2026', 'https://www.contabeis.com.br/noticias/81387/governo-eleva-aliquotas'],
    ['PL 6.155/2026', 'https://www25.senado.leg.br/web/atividade/materias/-/materia/6155']
  ];
  function renderFontes() {
    $('#fontes').innerHTML = FONTES.map(function (f) {
      return '<a href="' + esc(f[1]) + '" target="_blank" rel="noopener" class="tiny" style="display:flex;align-items:center;gap:7px;padding:7px 0;border-bottom:1px solid var(--line-2)">' +
        '<svg style="width:13px;height:13px;flex:0 0 13px;color:var(--teal-d)"><use href="#i-external"/></svg><span>' + esc(f[0]) + '</span></a>';
    }).join('');
  }

  /* ------------------------- Inicialização ------------------------- */
  function populateSelects() {
    const trats = Array.from(new Set(ROWS.map(function (r) { return r.trat; }))).sort();
    $('#fTrat').innerHTML = '<option value="">Todos</option>' + trats.map(function (t) { return '<option value="' + esc(t) + '">' + esc(t.length > 44 ? t.slice(0, 44) + '…' : t) + '</option>'; }).join('');
    const segs = ['Lista oficial', 'Lista oficial – conferir condição', 'Mapeamento próprio – conferir', 'Regra geral'];
    $('#fSeg').innerHTML = '<option value="">Todas</option>' + segs.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s) + '</option>'; }).join('');

    const sits = Array.from(new Set(ENQ_ROWS.map(function (r) { return r.sit; }))).sort();
    $('#enqSit').innerHTML = '<option value="">Todas</option>' + sits.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s) + '</option>'; }).join('');
    const origs = Array.from(new Set(ENQ_ROWS.map(function (r) { return r.origem; }))).sort();
    $('#enqOrig').innerHTML = '<option value="">Todas</option>' + origs.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s.length > 50 ? s.slice(0, 50) + '…' : s) + '</option>'; }).join('');

    preencherCsts();
  }

  function preencherCsts() {
    const csts = Array.from(new Set(D.cc.map(function (r) { return r[0]; }))).sort();
    $('#ccCst').innerHTML = '<option value="">Todos</option>' + csts.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s) + '</option>'; }).join('');
  }

  function renderAll() {
    renderPainel();
    if (S.consultaNcm) {
      renderConsulta(S.consultaNcm, parseNum($('#valorInput').value), $('#opInput').value, parseNum($('#qtdInput').value) || 1);
    } else { renderConsulta(null); }
    renderProdutos();
    renderTabela();
    renderEnq();
    renderCC();
    renderIS();
    buildVeic();
    calcVeic();
    renderComb();
    renderParametros();
    renderFontes();
  }

  load();
  populateSelects();
  renderAll();
  // restaura a lista salva no campo de texto
  if (S.produtos.length) {
    $('#prodText').value = S.produtos.map(function (p) {
      return p.ncm + (p.valor != null ? ';' + money(p.valor).replace('.', ',') : '');
    }).join('\n');
  }
  go('painel');

  let ultimaConsulta = 0;

  function aplicarCC(dados) {
    if (!dados?.cc?.length || !(dados.verificado > ultimaConsulta)) return;
    const filtro = $('#ccCst').value;
    D.cc = dados.cc;
    preencherCsts();
    if (D.cc.some(r => r[0] === filtro)) $('#ccCst').value = filtro;
    renderCC();
    renderPainel();
    ultimaConsulta = dados.verificado;
  }

  async function consultarCC(manual) {
    $('#ccEstado').textContent = 'Consultando a SVRS…';
    let mensagem = '';
    try {
      const resp = await csrfFetch('/rtc/cclasstrib', {method: manual ? 'POST' : 'GET', cache: 'no-store'});
      if (!resp.ok) {
        mensagem = [400, 403].includes(resp.status)
          ? 'Solicitação recusada (HTTP ' + resp.status + '). Recarregue a página.'
          : 'Serviço RTC indisponível (HTTP ' + resp.status + ').';
      } else if (!resp.headers.get('content-type')?.includes('application/json')) {
        mensagem = 'O servidor não retornou a tabela RTC em JSON.';
      } else {
        const dados = await resp.json();
        aplicarCC(dados);
        if (dados.falha || !dados.cc.length) mensagem = dados.motivo || 'Falha na consulta à SVRS.';
        else if (manual && dados.recente) mensagem = 'Consulta realizada há menos de um minuto.';
        if (dados.temporario) mensagem += ' Cache disponível somente em memória.';
      }
    } catch {
      mensagem = 'Não foi possível obter ou exibir a resposta do serviço RTC.';
    }
    if (!ultimaConsulta) {
      try {
        const reserva = await fetch('/static/rtc_svrs.json?v=20261229');
        if (reserva.ok) aplicarCC(await reserva.json());
      } catch { /* Preserva a tabela original. */ }
    }
    const data = ultimaConsulta
      ? 'Última consulta válida à SVRS em ' + new Date(ultimaConsulta * 1000).toLocaleString('pt-BR') + '.'
      : 'Base local de 13/12/2026.';
    const hoje = new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Fortaleza'}).format(new Date());
    const temDatas = D.cc.every(r => r[14]);
    const vigentes = D.cc.filter(r => r[14] <= hoje && (!r[12] || hoje < r[12])).length;
    const resumo = int(D.cc.length) + ' códigos no catálogo' + (temDatas ? ', ' + int(vigentes) + ' vigentes hoje' : '');
    $('#ccResumo').textContent = $('#ccEstado').textContent = resumo + '. ' + mensagem + ' ' + data;
  }

  let dataIS = 0;
  function aplicarIS(dados) {
    if (!dados.taxas || dados.verificado <= dataIS) return;
    const mapa = dados.mapa;
    if (!D.is.every(r => Array.isArray(dados.taxas[r[0]]) && dados.taxas[r[0]].length === 6) ||
        !Object.values(mapa).every(c => IS_BY_COD[c])) throw new Error();
    const mudou = D.is.some(r => Math.abs(r[5] - dados.taxas[r[0]][2]) > 1e-9 ||
      r[6] !== dados.taxas[r[0]][3] || Math.abs(r[3] - dados.taxas[r[0]][0]) > 1e-9);
    D.is.forEach(r => r.splice(3, 6, ...dados.taxas[r[0]]));
    ROWS.forEach(r => {
      r.isCod = mapa[r.ncm] || '';
      r.isSuj = !!r.isCod;
      r.isAliq = r.isSuj ? IS_BY_COD[r.isCod][5] : null;
      if (mudou && r.isSuj) r.isObs = 'Confira as exceções da categoria na MP 1.399 antes de aplicar a alíquota.';
    });
    D.meta.isCount = ROWS.filter(r => r.isSuj).length;
    VTIPOS.passageiros.base = IS_BY_COD.IS10[3];
    VTIPOS.picapes.base = IS_BY_COD.IS11[3];
    renderIS();
    calcVeic();
    renderPainel();
    renderTabela();
    renderProdutos();
    if (S.consultaNcm) renderConsulta(S.consultaNcm, parseNum($('#valorInput').value),
      $('#opInput').value, parseNum($('#qtdInput').value) || 1);
    dataIS = dados.verificado;
  }

  async function consultarIS(manual) {
    $('#isEstado').textContent = 'Consultando o Planalto…';
    let aviso = '';
    try {
      const resp = await csrfFetch('/rtc/imposto-seletivo', {method: manual ? 'POST' : 'GET', cache: 'no-store'});
      if (!resp.ok) aviso = 'Falha no serviço do IS (HTTP ' + resp.status + ').';
      else {
        const dados = await resp.json();
        aplicarIS(dados);
        aviso = dados.motivo || (manual && dados.recente ? 'Consulta realizada há menos de um minuto.' : '');
        if (dados.temporario) aviso += ' Cache somente em memória.';
      }
    } catch {
      aviso = 'Falha ao consultar a base do IS.';
    }
    const origem = dataIS ? 'Fontes conferidas em ' + new Date(dataIS * 1000).toLocaleString('pt-BR') + '.' :
      'Base local de 13/12/2026.';
    $('#isResumo').textContent = $('#isEstado').textContent = D.is.length + ' categorias e ' +
      D.meta.isCount + ' NCMs. ' + aviso + ' ' + origem;
  }

  async function atualizarBases(manual) {
    const botao = $('#ccAtualizar');
    botao.disabled = true;
    botao.textContent = 'Atualizando…';
    try {
      await Promise.allSettled([consultarCC(manual), consultarIS(manual)]);
    } finally {
      botao.disabled = false;
      botao.textContent = 'Atualizar bases tributárias';
    }
  }
  $('#ccAtualizar').addEventListener('click', () => atualizarBases(true));
  atualizarBases(false);

  // atalho: digitar em qualquer lugar foca a busca da consulta
  document.addEventListener('keydown', function (e) {
    if (e.key === '/' && document.activeElement.tagName !== 'INPUT' && document.activeElement.tagName !== 'TEXTAREA') {
      e.preventDefault();
      go('consulta');
      $('#ncmInput').focus();
    }
  });

})();

}

carregarRTC();
