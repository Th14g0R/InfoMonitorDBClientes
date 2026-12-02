"""Rota do Validador no blueprint principal."""
from flask import make_response, render_template


def configurar_validador(bp):
    """A rota usa a autenticação comum do blueprint de bancos."""

    @bp.route('/validador', endpoint='validador')
    def pagina_validador():
        resposta = make_response(render_template('validador.html', modo_validador=True))
        resposta.headers['Cache-Control'] = 'no-store, private'
        resposta.vary.add('Cookie')
        return resposta
