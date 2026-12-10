# -*- coding: utf-8 -*-
"""
Handler Principal do Bot - NOVA VERSÃO
Integra o fluxo de conversação com extração de dados e processamento
"""

import logging
import os
from typing import Dict, Optional, Tuple
from datetime import datetime, timedelta

from app.bot.swissre_automation import SwissReAutomation
from .conversation_flow import conversation_flow, ConversationState
from .data_extractor import data_extractor, is_update_intent
from app.bot.parser_validacao import normaliza_e_valida

logger = logging.getLogger(__name__)


class BotHandler:
    """
    Handler principal que coordena todo o fluxo do bot
    """

    def __init__(self, db_manager=None, ultramsg_api=None, swissre_automation=None):
        self.db_manager = db_manager
        self.ultramsg_api = ultramsg_api
        self.swissre_automation = swissre_automation
        logger.info("BotHandler inicializado")

    def process_message(self, phone: str, message: str, message_type: str = "text") -> Dict:
        """
        Processa mensagem recebida do usuário
        """
        try:
            logger.info(f"Processando mensagem de {phone}: {message[:50]}...")
            current_state = conversation_flow.get_conversation_state(phone)
            message_lower = (message or "").lower().strip()

            # Bloqueia mensagens enquanto a cotação está sendo processada.
            # Evita que o "1" de confirmação seja processado novamente.
            if current_state == ConversationState.COTACAO_PROCESSANDO:
                logger.info(
                    f"Mensagem ignorada para {phone}: cotação em processamento. "
                    f"Mensagem recebida: {message}"
                )

                return {
                    "status": "quotation_processing_ignore_message",
                    "state": current_state.value,
                    "message": "Cotação em processamento. Mensagem ignorada.",
                    "should_reply": False
                }


            conv = conversation_flow.conversations.get(phone, {})
            ignorar_1_ate = conv.get("ignorar_confirmacao_1_ate")

            if (
                current_state == ConversationState.COTACAO_CONCLUIDA
                and message_lower == "1"
                and ignorar_1_ate
                and datetime.now() < ignorar_1_ate
            ):
                logger.info(
                    f"Mensagem '1' ignorada para {phone}: provável duplicidade da confirmação anterior."
                )

                return {
                    "status": "duplicate_confirmation_ignored",
                    "state": current_state.value,
                    "message": "Mensagem duplicada ignorada.",
                    "should_reply": False
                }

            # Salvar mensagem recebida no banco (se disponível)
            if self.db_manager:
                self.db_manager.save_message(
                    phone=phone,
                    sender="user",
                    message=message,
                    message_type=message_type,
                    timestamp=datetime.now()
                )

            # Obter estado atual da conversa
            current_state = conversation_flow.get_conversation_state(phone)
            logger.info(f"Estado atual: {current_state.value}")


            # Verificar se conversa está com atendente
            if current_state == ConversationState.ATENDENTE_ATIVO:
                logger.info(f"Conversa com atendente ativo, não processar pelo bot")
                return {
                    "status": "agent_active",
                    "message": "Conversa sendo atendida por humano",
                    "should_reply": False
                }

            # Processar mensagem com extração de dados
            return self._process_with_data_extraction(phone, message, current_state)

        except Exception as e:
            logger.error(f"Erro ao processar mensagem: {str(e)}", exc_info=True)
            error_response = (
                "Desculpe, ocorreu um erro ao processar sua mensagem.\n\n"
                "Por favor, tente novamente ou digite 'atendente' para falar com um humano."
            )
            self._send_response(phone, error_response)
            return {
                "status": "error",
                "message": str(e),
                "should_reply": True,
                "response": error_response
            }

    def _process_with_data_extraction(
        self,
        phone: str,
        message: str,
        current_state: ConversationState
    ) -> Dict:
        """
        Processa mensagem com extração de dados
        """
        # Extrair dados da mensagem (apenas em estados de cotação)
        # Dados atuais
        existing_data = conversation_flow.get_conversation_data(phone)

        # 🔥 Detecta se é edição
        is_update = is_update_intent(message)


        message_lower = message.lower().strip()

        # 🔥 NÃO EXTRAI DADOS SE FOR CONTROLE
        is_control = message_lower in ['0', '1', '2', '3', 'sim', 'nao', 'não']

        current_state = conversation_flow.get_conversation_state(phone)
        # Bloqueia qualquer nova mensagem enquanto a cotação está sendo processada
        # para evitar reset do fluxo e reenvio da saudação/menu.
        if current_state == ConversationState.COTACAO_PROCESSANDO:
            logger.info(
                f"Mensagem ignorada para {phone}: cotação já está em processamento. "
                f"Mensagem recebida: {message}"
            )

            return {
                "status": "quotation_already_processing",
                "state": current_state.value,
                "message": "Cotação já está em processamento",
                "should_reply": False
            }

        if current_state == ConversationState.COTACAO_EDITANDO:
            extracted_data = {}
        else:
            if is_control:
                extracted_data = {}
            else:
                extracted_data = data_extractor.extract_data(message, existing_data)


        # 🔥 MERGE CONTROLADO
        merged_data = existing_data.copy() if existing_data else {}

        alteracoes = []

        for key, value in extracted_data.items():
            if value and str(value).strip():

                old_value = merged_data.get(key)

                # 🔥 regra:
                # - se for update → permite sobrescrever
                # - se não for → só preenche se não existir
                if is_update:
                    if old_value != value:
                        merged_data[key] = value
                        alteracoes.append(f"{key}: {old_value} → {value}")
                else:
                    if key not in merged_data or not merged_data.get(key):
                        merged_data[key] = value


        # Normaliza
        dados_normalizados, faltantes = normaliza_e_valida(merged_data)

        # 🚀 AGORA SIM chama o flow
        data_to_flow = {} if (current_state == ConversationState.COTACAO_EDITANDO or is_control) else merged_data

        logger.info(f"Estado antes do flow: {current_state.value}")
        logger.info(f"Dados existentes: {existing_data}")
        logger.info(f"Dados extraídos: {extracted_data}")
        logger.info(f"Dados enviados ao flow: {data_to_flow}")

        next_state, response = conversation_flow.process_user_input(
            phone,
            message,
            data_to_flow
        )

        # Verificar se precisa processar cotação
        if next_state == ConversationState.COTACAO_PROCESSANDO:
            return self._process_quotation(phone, conversation_flow.get_conversation_data(phone), response)

        # As alterações ficam só no log: o cliente já vê os dados atualizados no resumo.
        if alteracoes:
            logger.info("Dados atualizados pelo cliente: %s", "; ".join(alteracoes))

        # Enviar resposta
        self._send_response(phone, response)

        # Salvar resposta no banco
        if self.db_manager:
            self.db_manager.save_message(
                phone=phone,
                sender="bot",
                message=response,
                message_type="text",
                timestamp=datetime.now()
            )

        return {
            "status": "success",
            "state": next_state.value,
            "response": response,
            "extracted_data": extracted_data,
            "missing_fields": conversation_flow.get_missing_fields(phone),
            "should_reply": True
        }

    def _process_quotation(self, phone: str, data: Dict, initial_response: str) -> Dict:
        """
        Processa a cotação usando automação SwissRe
        """
        try:
            # Enviar mensagem inicial de processamento
            self._send_response(phone, initial_response)

            if self.db_manager:
                self.db_manager.save_message(
                    phone=phone,
                    sender="bot",
                    message=initial_response,
                    message_type="text",
                    timestamp=datetime.now()
                )

            # Executar automação SwissRe
            if not self.swissre_automation:
                logger.warning("SwissRe automation não disponível, simulando sucesso")

                success_message = (
                    "*Cotação simulada com sucesso!*\n\n"
                    "Em produção, o PDF seria gerado aqui.\n\n"
                    "*Deseja mais alguma informação?*\n\n"
                    "Digite:\n"
                    "*1* - Fazer nova cotação\n"
                    "*2* - Falar com atendente\n"
                    "*3* - Encerrar atendimento"
                )

                conversation_flow.set_conversation_state(
                    phone,
                    ConversationState.COTACAO_CONCLUIDA
                )

                self._send_response(phone, success_message)

                return {
                    "status": "quotation_simulated",
                    "state": ConversationState.COTACAO_CONCLUIDA.value,
                    "response": success_message,
                    "should_reply": True
                }

            logger.info(f"Iniciando automação SwissRe para {phone}")

            result = SwissReAutomation.generate_quotation_pdf(data)

            logger.info(
                "Resultado automação SwissRe para %s: success=%s, pdf_pending=%s, "
                "requires_agent=%s, quotation_number=%s, pdf_path=%s, document_error=%s, "
                "document_status_code=%s",
                phone,
                result.get("success"),
                result.get("pdf_pending"),
                result.get("requires_agent"),
                result.get("quotation_number"),
                result.get("pdf_path"),
                result.get("document_error"),
                result.get("document_status_code")
            )

            # PDF pendente precisa vir ANTES do success,
            # porque nesse caso success=True e pdf_pending=True.
            if result.get("pdf_pending"):
                cotacao_id = result.get("quotation_number")
                motivo_pdf = (
                    result.get("document_error")
                    or result.get("message")
                    or "PDF ainda não disponível na SwissRe."
                )

                logger.warning(
                    "PDF pendente para cotação %s | phone=%s | issuance_id=%s | "
                    "document_status_code=%s | erro=%s",
                    cotacao_id,
                    phone,
                    result.get("issuance_id"),
                    result.get("document_status_code"),
                    motivo_pdf
                )

                try:
                    if self.db_manager:
                        salvou_pendente = self.db_manager.save_quotation(
                            phone=phone,
                            client_data=data,
                            pdf_path=None,
                            status="pdf_pending",
                            completed_by="bot",
                            cotacao_id=cotacao_id
                        )
                        if salvou_pendente:
                            logger.info(
                                "Cotação %s registrada no portal com status pdf_pending",
                                cotacao_id
                            )
                        else:
                            logger.error(
                                "Falha ao registrar cotação pendente %s no PostgreSQL",
                                cotacao_id
                            )
                except Exception as e:
                    logger.error(
                        "Erro ao salvar cotação PDF pendente no portal: %s",
                        str(e),
                        exc_info=True
                    )

                pending_message = (
                    f"*Cotação #{cotacao_id} criada com sucesso!* ✅\n\n"
                    "A cotação foi gerada na seguradora, porém o PDF ainda não ficou disponível "
                    "por timeout na geração do documento.\n\n"
                    "Vou encaminhar esta conversa para um atendente acompanhar a emissão do PDF "
                    "e enviar a proposta assim que o documento estiver disponível."
                )

                conversation_flow.set_conversation_state(
                    phone,
                    ConversationState.AGUARDANDO_ATENDENTE
                )

                self._send_response(phone, pending_message)

                if self.db_manager:
                    self.db_manager.save_message(
                        phone=phone,
                        sender="bot",
                        message=pending_message,
                        message_type="text",
                        timestamp=datetime.now()
                    )

                conversation_flow.add_cotacao_realizada(phone, {
                    "cotacao_id": cotacao_id,
                    "data": data,
                    "pdf_path": None,
                    "pdf_pending": True,
                    "document_error": motivo_pdf,
                    "timestamp": datetime.now().isoformat()
                })

                return {
                    "status": "quotation_pdf_pending",
                    "state": ConversationState.AGUARDANDO_ATENDENTE.value,
                    "cotacao_id": cotacao_id,
                    "pdf_path": None,
                    "error": motivo_pdf,
                    "response": pending_message,
                    "should_reply": True
                }

            # Sucesso real: cotação criada + PDF gerado
            if result.get("success"):
                pdf_path = result.get("pdf_path")
                cotacao_id = result.get("quotation_number")

                if self.db_manager and pdf_path:
                    self.db_manager.save_quotation_pdf(
                        phone=phone,
                        cotacao_id=cotacao_id,
                        pdf_path=pdf_path,
                        data=data
                    )

                try:
                    if self.db_manager:
                        salvou = self.db_manager.save_quotation(
                            phone=phone,
                            client_data=data,
                            pdf_path=pdf_path,
                            status="completed",
                            completed_by="bot",
                            cotacao_id=cotacao_id
                        )

                        if not salvou:
                            logger.error(
                                "Falha ao registrar cotação %s no PostgreSQL",
                                cotacao_id
                            )
                        else:
                            logger.info(
                                "Cotação %s registrada na collection quotations",
                                cotacao_id
                            )
                except Exception as e:
                    logger.error(f"Erro ao salvar cotação no portal: {str(e)}")

                # Enviar os PDFs escolhidos em "Envio da cotação" (portal) e verificar o retorno.
                arquivos = self._arquivos_da_cotacao(cotacao_id, pdf_path, data) if pdf_path else []
                enviados = 0
                confirmados = 0
                if self.ultramsg_api:
                    for indice, arquivo in enumerate(arquivos):
                        try:
                            caption = f"Sua cotação {cotacao_id} foi gerada com sucesso!" if indice == 0 else ""
                            resposta_documento = self.ultramsg_api.send_document(
                                phone, arquivo, caption
                            )
                            if isinstance(resposta_documento, dict):
                                aceito = bool(
                                    resposta_documento.get("messageId")
                                    or resposta_documento.get("zaapId")
                                    or resposta_documento.get("sent") is True
                                )
                            else:
                                aceito = resposta_documento is True
                            # A fila do WhatsApp entrega na ordem de saída: espera este PDF sair
                            # antes do próximo e da mensagem final, que deve ser a última.
                            situacao = None
                            espera = getattr(self.ultramsg_api, "wait_sent", None)
                            if aceito and espera and isinstance(resposta_documento, dict)                                     and resposta_documento.get("messageId"):
                                situacao = espera(resposta_documento["messageId"])
                                if situacao is False:
                                    aceito = False
                                    logger.warning(
                                        "PDF %s da cotação %s não foi enviado pelo WhatsApp",
                                        os.path.basename(arquivo), cotacao_id
                                    )
                            confirmados += 1 if situacao is True else 0
                            enviados += 1 if aceito else 0
                        except Exception:
                            logger.exception(
                                "Falha ao enviar PDF da cotação %s para %s",
                                cotacao_id, phone
                            )
                pdf_enviado = bool(arquivos) and enviados == len(arquivos)

                if pdf_enviado and confirmados == len(arquivos):
                    mensagem_documento = (
                        "Os documentos PDF foram enviados acima." if len(arquivos) > 1
                        else "O documento PDF foi enviado acima."
                    )
                elif pdf_enviado and len(arquivos) > 1:
                    mensagem_documento = "Os documentos PDF foram aceitos para envio pelo WhatsApp."
                elif pdf_enviado:
                    mensagem_documento = "O documento PDF foi aceito para envio pelo WhatsApp."
                else:
                    mensagem_documento = (
                        "O PDF foi gerado, mas não foi possível confirmar o envio "
                        "pelo WhatsApp. Nossa equipe poderá encaminhá-lo."
                    )

                success_message = (
                    f"*Cotação #{cotacao_id} concluída com sucesso!*\n\n"
                    f"{mensagem_documento}\n\n"
                    "*Deseja mais alguma informação?*\n\n"
                    "Digite:\n"
                    "*1* - Fazer nova cotação\n"
                    "*2* - Falar com atendente\n"
                    "*3* - Encerrar atendimento"
                )

                conversation_flow.set_conversation_state(
                    phone,
                    ConversationState.COTACAO_CONCLUIDA
                )

                conversation_flow.conversations[phone]["ignorar_confirmacao_1_ate"] = (
                    datetime.now() + timedelta(seconds=10)
                )

                self._send_response(phone, success_message)

                if self.db_manager:
                    self.db_manager.save_message(
                        phone=phone,
                        sender="bot",
                        message=success_message,
                        message_type="text",
                        timestamp=datetime.now()
                    )

                conversation_flow.add_cotacao_realizada(phone, {
                    "cotacao_id": cotacao_id,
                    "data": data,
                    "pdf_path": pdf_path,
                    "timestamp": datetime.now().isoformat()
                })

                return {
                    "status": "quotation_success",
                    "state": ConversationState.COTACAO_CONCLUIDA.value,
                    "cotacao_id": cotacao_id,
                    "pdf_path": pdf_path,
                    "response": success_message,
                    "should_reply": True
                }

            # Falha que exige atendente
            if result.get("requires_agent"):
                motivo = result.get(
                    "message",
                    "A cotação precisa de análise manual por um atendente."
                )

                agent_message = (
                    "*Sua cotação precisa de análise manual.*\n\n"
                    f"Motivo: {motivo}\n\n"
                    "Vou transferir esta conversa para um atendente humano para continuar o atendimento."
                )

                conversation_flow.set_conversation_state(
                    phone,
                    ConversationState.AGUARDANDO_ATENDENTE
                )

                self._send_response(phone, agent_message)

                if self.db_manager:
                    self.db_manager.save_message(
                        phone=phone,
                        sender="bot",
                        message=agent_message,
                        message_type="text",
                        timestamp=datetime.now()
                    )

                return {
                    "status": "quotation_requires_agent",
                    "state": ConversationState.AGUARDANDO_ATENDENTE.value,
                    "response": agent_message,
                    "should_reply": True
                }

            # Falha comum
            error_msg = result.get("message", "Erro desconhecido")
            failure_message = (
                "*Não foi possível processar sua cotação.*\n\n"
                f"Motivo: {error_msg}\n\n"
                "Por favor, tente novamente ou fale com um atendente.\n\n"
                "Digite:\n"
                "*1* - Tentar novamente\n"
                "*2* - Falar com atendente"
            )

            conversation_flow.set_conversation_state(
                phone,
                ConversationState.COTACAO_COLETANDO
            )

            self._send_response(phone, failure_message)

            if self.db_manager:
                self.db_manager.save_message(
                    phone=phone,
                    sender="bot",
                    message=failure_message,
                    message_type="text",
                    timestamp=datetime.now()
                )

            return {
                "status": "quotation_failed",
                "state": ConversationState.COTACAO_COLETANDO.value,
                "error": error_msg,
                "response": failure_message,
                "should_reply": True
            }

        except Exception as e:
            logger.error(f"Erro ao processar cotação: {str(e)}", exc_info=True)

            error_message = (
                "*Erro ao processar cotação*\n\n"
                "Desculpe, ocorreu um erro inesperado.\n\n"
                "Um atendente irá entrar em contato com você em breve.\n\n"
                "Digite 'atendente' para falar com um humano agora."
            )

            self._send_response(phone, error_message)

            return {
                "status": "quotation_error",
                "error": str(e),
                "response": error_message,
                "should_reply": True
            }

    def _arquivos_da_cotacao(self, cotacao_id, pdf_path: str, data: Dict) -> list:
        """PDFs para o cliente conforme "Envio da cotação" no portal: o da SwissRe, o modelo da
        corretora ou os dois. Sem o modelo (erro ou template ausente), vai o PDF da SwissRe."""
        opcoes = {"send_swissre_pdf": True, "send_template": False}
        obter = getattr(self.db_manager, "quotation_delivery", None)
        if obter:
            try:
                opcoes = obter() or opcoes
            except Exception:
                logger.exception("Opções de envio indisponíveis; segue só o PDF da SwissRe")
        arquivos = []
        if opcoes.get("send_template"):
            modelo = self._gerar_modelo(cotacao_id, pdf_path, data, opcoes)
            if modelo:
                arquivos.append(modelo)
        if opcoes.get("send_swissre_pdf", True) or not arquivos:
            arquivos.insert(0, pdf_path)
        return arquivos

    def _gerar_modelo(self, cotacao_id, pdf_path: str, data: Dict, opcoes: Dict) -> Optional[str]:
        """Preenche o template do portal com os valores do PDF da SwissRe e grava o PDF gerado."""
        from .quote_template import TemplateError, render_quotation
        try:
            template = self.db_manager.quotation_template() if self.db_manager else None
            if not template:
                raise TemplateError("nenhum template enviado no portal")
            with open(pdf_path, "rb") as handle:
                swissre = handle.read()
            nome, conteudo = render_quotation(swissre, template, (data or {}).get("nome_animal", ""), opcoes)
            caminho = os.path.join(os.path.dirname(pdf_path), nome)
            with open(caminho, "wb") as handle:
                handle.write(conteudo)
            self.db_manager.save_document(f"{cotacao_id}_modelo", nome, conteudo)
            logger.info("Cotação %s: modelo da corretora gerado (%s KB)", cotacao_id, len(conteudo) // 1024)
            return caminho
        except Exception as error:
            logger.warning("Cotação %s: modelo da corretora não gerado (%s); segue o PDF da SwissRe",
                           cotacao_id, error)
            return None

    def _send_response(self, phone: str, message: str):
        """Envia resposta via UltraMsg"""
        try:
            if self.ultramsg_api:
                self.ultramsg_api.send_message(phone, message)
                logger.info(f"Resposta enviada para {phone}")
            else:
                logger.warning(f"UltraMsg API não disponível, mensagem não enviada: {message[:50]}")
        except Exception as e:
            logger.error(f"Erro ao enviar resposta: {str(e)}")

    def handle_agent_takeover(self, phone: str, agent_id: str):
        """Marca conversa como assumida por atendente humano"""
        conversation_flow.set_conversation_state(phone, ConversationState.ATENDENTE_ATIVO)
        if self.db_manager:
            self.db_manager.assign_agent(phone, agent_id)
        logger.info(f"Conversa {phone} assumida pelo agente {agent_id}")

    def handle_agent_release(self, phone: str):
        """Libera conversa de volta para o bot"""
        conversation_flow.reset_conversation(phone)
        if self.db_manager:
            self.db_manager.release_agent(phone)
        logger.info(f"Conversa {phone} liberada de volta para o bot")
