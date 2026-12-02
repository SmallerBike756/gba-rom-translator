# Prompt para iniciar o novo chat

Cole o texto abaixo na primeira mensagem do novo chat e **anexe**: `gba_text_projeto_etapa8_v2.zip` (e, se quiser rodar os testes que dependem dela, a ROM — ela não vem no ZIP).

---

Estou continuando um projeto já em andamento: um **tradutor automático de ROMs de GBA** (jogo atual: *Mario & Luigi: Superstar Saga*, Europe). Anexei o pacote `gba_text_projeto_etapa8_v2.zip` com o código, a especificação, os testes e as evidências. As Etapas **0 a 8 estão concluídas e aprovadas**; **não as refaça**.

**Antes de qualquer outra coisa, faça somente isto (modo leitura):**
1. Descompacte o ZIP numa pasta de trabalho e **não modifique nenhum arquivo do pacote**; rode tudo em uma **cópia temporária**.
2. Leia, nesta ordem: `CONTINUIDADE.md` → `docs/TEXT_FORMAT_SPEC.md` → `docs/TECH_DEBT.md` → `tests/README.md`.
3. Verifique a integridade com `sha256sum -c MANIFEST.sha256` (dentro da pasta `gba_text_projeto/`) e rode `python3 -m unittest discover -s tests` na cópia. O esperado **sem ROM** é 253 testes, `OK` com 10 ou 11 ignorados (explicados em `CONTINUIDADE.md` §6).
4. Me apresente um resumo curto do que entendeu (arquitetura, estado, regras de colaboração, próxima tarefa) e do resultado dessa verificação. **Pare e espere minha aprovação.**

**Regras que valem o tempo todo** (detalhes em `CONTINUIDADE.md` §2): pare e apresente os resultados antes de cada etapa; se houver ambiguidade entre a SPEC e as fixtures, **relate antes de decidir**; hipótese nunca vira regra de parser; **não altere** os 10 `.py` legados, a `.tbl`, o perfil real (exceto na Etapa 9, aprovada, com cópia `.before`) nem o `gba_relocator.py`; não integre o `gba_text_format.py` ao tradutor, ao layout, ao relocator nem ao `gba_rom.py` sem minha aprovação; separe sempre o que foi testado sem ROM do que depende da ROM; nunca inclua ROMs comerciais em pacotes.

**Próxima tarefa (só depois da minha aprovação):** Etapa 9 — gravar a seção `text_format` no perfil real do M&L (aditiva, com cópia `.before` feita **antes**, baseline regravado de propósito). Está detalhada em `CONTINUIDADE.md` §9.

Responda em português.
