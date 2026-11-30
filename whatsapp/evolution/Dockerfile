# Evolution API 2.3.7 com correção da chave de sincronização de estado (etiquetas do WhatsApp Business).
#
# Ao reler do Redis/banco a chave "app-state-sync-key", a 2.3.7 usa AppStateSyncKeyData.create(), que mantém
# keyData como texto base64. O Baileys então deriva a chave errada e a coleção "regular" (etiquetas e
# conversas etiquetadas) falha com "bad decrypt" alguns minutos depois de conectar, quando o cache em memória
# expira. fromObject() converte o base64 em bytes, como faz o useMultiFileAuthState do próprio Baileys.
FROM evoapicloud/evolution-api:v2.3.7

RUN set -eu; \
    for file in /evolution/dist/main.js /evolution/dist/main.mjs; do \
      [ -f "$file" ] || continue; \
      sed -i 's/AppStateSyncKeyData\.create(/AppStateSyncKeyData.fromObject(/g' "$file"; \
      if grep -q 'AppStateSyncKeyData\.create(' "$file"; then echo "correção incompleta em $file" >&2; exit 1; fi; \
    done; \
    test "$(grep -o 'AppStateSyncKeyData\.fromObject(' /evolution/dist/main.js | wc -l)" -ge 1
