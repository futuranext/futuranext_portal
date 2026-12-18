-- Verificação em duas etapas só para quem escolher ativar (pedido de 18/12/2026), inclusive a equipe
-- FuturaNext e a área /admin. Quem tem autenticador verificado continua informando o código; quem não tem
-- entra só com a senha. Ativar e desativar fica em "Meus dados" no portal.
CREATE OR REPLACE FUNCTION futuranext.mfa_required() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT futuranext.actor() IS NULL
        OR EXISTS (SELECT FROM auth.mfa_factors
                   WHERE user_id = futuranext.actor() AND status::text = 'verified')
$$;

-- Regras do banco que pediam aal2 (equipe, gestão de usuários, certificado fiscal, exclusão de usuário):
-- passam a aceitar a sessão por senha de quem não ativou a verificação.
CREATE OR REPLACE FUNCTION futuranext.has_mfa() RETURNS boolean LANGUAGE sql STABLE SET search_path = ''
AS $$
    SELECT COALESCE(current_setting('fn.aal', true) = 'aal2', false) OR NOT futuranext.mfa_required()
$$;

-- Autenticadores cadastrados quando a verificação era obrigatória: removidos de todos os usuários.
-- Quem quiser volta a ativar em "Meus dados" (novo QR).
DELETE FROM auth.mfa_factors;
