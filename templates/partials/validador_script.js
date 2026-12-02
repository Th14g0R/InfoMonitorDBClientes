function modulo10(str7) {
  const d = str7.split('').map(Number);
  const sumOdd = d[0] + d[2] + d[4] + d[6];
  const sumEven = d[1] + d[3] + d[5];
  const total = sumOdd * 3 + sumEven;
  const rem = total % 10;
  return rem === 0 ? 0 : 10 - rem;
}

function checksum12(str12) {
  const weights = [1, 3, 1, 3, 1, 3, 1, 3, 1, 3, 1, 3];
  let sum = 0;
  for (let i = 0; i < 12; i++) {
    sum += parseInt(str12[i], 10) * weights[i];
  }
  const rem = sum % 10;
  return rem === 0 ? 0 : 10 - rem;
}

function gerarChaveCliente(preChave) {
  const d1 = modulo10(preChave + '9');
  const mid4 = Math.floor(Math.random() * 10000).toString().padStart(4, '0');
  const str12 = preChave + '9' + d1 + mid4;
  const d13 = checksum12(str12);
  return str12 + d13;
}

function calcularSenhaDiaria(ano, mes, dia) {
  const mUnits = mes % 10;
  const mTens = Math.floor(mes / 10);
  const base = (ano * 10) + mUnits;
  const diaInvertido = parseInt(dia.toString().split('').reverse().join(''), 10);
  if (dia < 10) {
    return (base * dia * 10000) + (mTens * dia * 1000) + (dia * dia * 10);
  } else {
    return (base * diaInvertido * 1000) + (mTens * diaInvertido * 100) + (diaInvertido * dia);
  }
}

function iniciarValidadorMenu() {
  if (typeof document === 'undefined') return;

  const preInput = document.getElementById('preChaveInput');
  const modal = document.getElementById('validadorModal');
  const btnFechar = document.getElementById('validadorModalFechar');
  const chaveValor = document.getElementById('chaveValor');
  const preResumo = document.getElementById('validadorPreResumo');
  const copiaStatus = document.getElementById('validadorCopiaStatus');
  const senhaBtn = document.getElementById('validadorSenhaBtn');
  const senhaHojeValor = document.getElementById('senhaHojeValor');
  const senhaStatus = document.getElementById('validadorSenhaStatus');

  if (!preInput || !modal || !btnFechar || !chaveValor || !senhaHojeValor) return;
  if (modal.dataset && modal.dataset.validadorInit === '1') return;
  if (modal.dataset) modal.dataset.validadorInit = '1';

  if (document.body && modal.parentElement !== document.body) {
    document.body.appendChild(modal);
  }

  let dataAtiva = '';

  function atualizarSenhaDia() {
    const agora = new Date();
    const chaveData = agora.toDateString();
    if (chaveData === dataAtiva) return;
    dataAtiva = chaveData;

    const ano = agora.getFullYear();
    const mes = agora.getMonth() + 1;
    const dia = agora.getDate();
    senhaHojeValor.textContent = String(calcularSenhaDiaria(ano, mes, dia));
  }

  async function copiarTextoComFallback(texto, origem) {
    if (!texto) return false;

    let copiado = false;
    if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(texto);
        copiado = true;
      } catch {
        copiado = false;
      }
    }

    if (!copiado && typeof document !== 'undefined' && document.body && typeof document.createElement === 'function') {
      const aux = document.createElement('textarea');
      const focoAnterior = document.activeElement;
      aux.value = texto;
      aux.setAttribute('readonly', '');
      aux.setAttribute('aria-hidden', 'true');
      aux.style.position = 'fixed';
      aux.style.left = '-9999px';
      aux.style.top = '0';
      aux.style.opacity = '0';
      document.body.appendChild(aux);
      try {
        aux.focus();
        aux.select();
        if (typeof aux.setSelectionRange === 'function') {
          aux.setSelectionRange(0, texto.length);
        }
        copiado = Boolean(document.execCommand && document.execCommand('copy'));
      } catch {
        copiado = false;
      } finally {
        aux.remove();
        if (focoAnterior && typeof focoAnterior.focus === 'function') {
          focoAnterior.focus();
        }
      }
    }

    if (!copiado && origem && typeof window !== 'undefined' && typeof window.getSelection === 'function' && typeof document !== 'undefined' && typeof document.createRange === 'function') {
      const sel = window.getSelection();
      if (sel) {
        const range = document.createRange();
        range.selectNodeContents(origem);
        sel.removeAllRanges();
        sel.addRange(range);
      }
    }

    return copiado;
  }

  function mostrarFeedback(alvo, texto, duracao, container) {
    if (!alvo) return;
    if (alvo._timerCopia) {
      clearTimeout(alvo._timerCopia);
    }
    alvo.textContent = texto;
    if (container) {
      container.classList.add('copiado');
    }
    if (duracao > 0) {
      alvo._timerCopia = setTimeout(() => {
        alvo.textContent = '';
        if (container) {
          container.classList.remove('copiado');
        }
        delete alvo._timerCopia;
      }, duracao);
    }
  }

  function modalAberto() {
    return modal.classList.contains('active');
  }

  function abrirModalValidador(preChave) {
    chaveValor.textContent = gerarChaveCliente(preChave);
    if (preResumo) preResumo.textContent = preChave;
    if (copiaStatus) {
      if (copiaStatus._timerCopia) {
        clearTimeout(copiaStatus._timerCopia);
        delete copiaStatus._timerCopia;
      }
      copiaStatus.textContent = 'Clique na chave para copiar';
    }
    modal.classList.add('active');
    modal.setAttribute('aria-hidden', 'false');
    chaveValor.focus();
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => {
        if (modalAberto() && document.activeElement !== chaveValor && document.activeElement !== btnFechar) {
          chaveValor.focus();
        }
      });
    }
  }

  function fecharModalValidador({ limparEntrada = true, restaurarFoco = true } = {}) {
    modal.classList.remove('active');
    modal.setAttribute('aria-hidden', 'true');
    chaveValor.textContent = '';
    if (preResumo) preResumo.textContent = '';
    if (copiaStatus) {
      if (copiaStatus._timerCopia) {
        clearTimeout(copiaStatus._timerCopia);
        delete copiaStatus._timerCopia;
      }
      copiaStatus.textContent = '';
    }
    if (limparEntrada) {
      preInput.value = '';
    }
    if (restaurarFoco) {
      preInput.focus();
    }
  }

  preInput.addEventListener('input', () => {
    const digitos = preInput.value.replace(/\D/g, '').slice(0, 6);
    preInput.value = digitos;

    if (digitos.length === 6) {
      abrirModalValidador(digitos);
    } else if (modalAberto()) {
      fecharModalValidador({ limparEntrada: false, restaurarFoco: false });
    }
  });

  chaveValor.addEventListener('click', async () => {
    const chave = chaveValor.textContent;
    if (!chave) return;
    const copiado = await copiarTextoComFallback(chave, chaveValor);
    mostrarFeedback(copiaStatus, copiado ? 'Copiada' : 'Use Ctrl+C', copiado ? 1800 : 2500);
  });

  if (senhaBtn) {
    senhaBtn.addEventListener('click', async () => {
      atualizarSenhaDia();
      const senha = senhaHojeValor.textContent;
      const copiado = await copiarTextoComFallback(senha, senhaHojeValor);
      mostrarFeedback(senhaStatus, copiado ? 'Copiada' : 'Ctrl+C', copiado ? 1800 : 2500, senhaBtn);
    });
  }

  btnFechar.addEventListener('click', () => {
    fecharModalValidador();
  });

  modal.addEventListener('click', (evento) => {
    if (evento.target === modal) {
      fecharModalValidador();
    }
  });

  const focaveisModal = [btnFechar, chaveValor];
  document.addEventListener('keydown', (evento) => {
    if (!modalAberto()) return;
    if (evento.key === 'Escape') {
      evento.preventDefault();
      fecharModalValidador();
      return;
    }
    if (evento.key === 'Tab') {
      const idx = focaveisModal.indexOf(document.activeElement);
      evento.preventDefault();
      if (evento.shiftKey) {
        const anterior = idx <= 0 ? focaveisModal[focaveisModal.length - 1] : focaveisModal[idx - 1];
        anterior.focus();
      } else {
        const proximo = idx === -1 || idx >= focaveisModal.length - 1 ? focaveisModal[0] : focaveisModal[idx + 1];
        proximo.focus();
      }
    }
  });

  if (typeof window !== 'undefined') {
    window.addEventListener('focus', atualizarSenhaDia);
    setInterval(atualizarSenhaDia, 15000);
  }
  document.addEventListener('visibilitychange', atualizarSenhaDia);
  atualizarSenhaDia();
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', iniciarValidadorMenu);
  } else {
    iniciarValidadorMenu();
  }
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    modulo10,
    checksum12,
    gerarChaveCliente,
    calcularSenhaDiaria,
    iniciarValidadorMenu,
  };
}
