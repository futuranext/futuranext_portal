-- Verificação em duas etapas opcional para quem ainda não cadastrou autenticador (pedido de 16/12/2026):
-- o cliente troca a senha e entra no portal; o autenticador pode ser ativado depois em "Minha conta".
-- Continua obrigatória para quem já tem autenticador verificado (os usuários atuais) e para a equipe
-- FuturaNext (platform_roles). A API consulta esta função quando a sessão é só por senha (aal1).
-- As regras do banco que já exigiam a verificação (equipe, gestão de usuários) não mudam.
CREATE FUNCTION futuranext.mfa_required() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT futuranext.actor() IS NULL
        OR EXISTS (SELECT FROM futuranext.platform_roles WHERE user_id = futuranext.actor())
        OR EXISTS (SELECT FROM auth.mfa_factors
                   WHERE user_id = futuranext.actor() AND status::text = 'verified')
$$;
REVOKE ALL ON FUNCTION futuranext.mfa_required() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION futuranext.mfa_required() TO fn_app;
