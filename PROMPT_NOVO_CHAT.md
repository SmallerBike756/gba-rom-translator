# Prompt para iniciar o novo chat

Cole o texto abaixo na primeira mensagem do novo chat e **anexe**: `gba_text_projeto_atualizacao1.zip` (e, se quiser rodar os testes que dependem dela, a ROM — ela não vem no ZIP).

---

Estou continuando um projeto já em andamento: um **tradutor automático de ROMs de GBA** (jogo atual: *Mario & Luigi: Superstar Saga*, Europe). Anexei o pacote `gba_text_projeto_atualizacao1.zip` com o código, a especificação, os testes e as evidências. As Etapas **0 a 10 e a Atualização 1 estão concluídas e aprovadas**; **não as refaça**.

**Antes de qualquer outra coisa, faça somente isto (modo leitura):**
1. Descompacte o ZIP numa pasta de trabalho e **não modifique nenhum arquivo do pacote**; rode tudo em uma **cópia temporária**.
2. Leia, nesta ordem: `CONTINUIDADE.md` → `docs/TEXT_FORMAT_SPEC.md` → `docs/SCHEMA_GBA_TABLE_TEXT.md` → `docs/TECH_DEBT.md` → `tests/README.md`.
3. Verifique a integridade com `sha256sum -c MANIFEST.sha256` (dentro da pasta `gba_text_projeto/`) e rode `python3 -m unittest discover -s tests` na cópia. O esperado **sem ROM** é 352 testes, `OK` com 14 ignorados (explicados em `CONTINUIDADE.md` §6); com a ROM, `OK` com 0 ou 1 ignorado.
4. Me apresente um resumo curto do que entendeu (arquitetura, estado, regras de colaboração, pendências) e do resultado dessa verificação. **Pare e espere minha aprovação.**

**Regras que valem o tempo todo** (detalhes em `CONTINUIDADE.md` §2): pare e apresente os resultados antes de cada etapa; se houver ambiguidade entre a SPEC, as fixtures e o perfil real, **relate antes de decidir**; hipótese nunca vira regra de parser; **não altere** os 10 `.py` legados, a `.tbl`, o perfil real nem o `gba_relocator.py` sem minha aprovação explícita (e, se algum deles mudar, regrave o baseline **de propósito** e documente); não integre o `gba_text_format.py` ao tradutor, ao layout, ao relocator nem ao `gba_rom.py` sem minha aprovação; **não implemente o Layout Engine nem reformule o fluxo de tradução por IA** sem decisão própria; separe sempre o que foi testado sem ROM do que depende da ROM; nunca inclua ROMs comerciais em pacotes.

**Próxima tarefa:** **nenhuma está iniciada.** As pendências (todas dependem da minha decisão) estão em `CONTINUIDADE.md` §9: endurecimento opcional da leitura de entradas da CLI (muda o contrato), `validate_entry`, TD-14, Layout Engine, integração com o tradutor e teste de `FF 35` em emulador. Aguarde minha escolha.

Responda em português.
