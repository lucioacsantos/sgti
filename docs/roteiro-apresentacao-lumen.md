# Roteiro de Apresentação — LUMEN
**Gerência / Gerência Executiva · Dezembro/2026 · ~30 min + 5 min de perguntas**

> Substitui e atualiza `apresentacao-gerencial.md` (26/10/2026). Novidades da rodada:
> grafo visual do Mapa de TI **entregue**, integração vRNI v2, correlação vCenter/Satellite
> e laboratório de testes com dados de produção.

---

## Estrutura em 7 blocos

| # | Bloco | Duração | Modo |
|---|-------|---------|------|
| 1 | Abertura: o produto tem nome | 2 min | Fala |
| 2 | A evolução — de planilha a sistema nervoso | 5 min | Fala + slide |
| 3 | Demonstração guiada (o gerente vê, não ouve) | 8 min | Live demo |
| 4 | ⭐ Pontos fortes — automações de coleta | 6 min | Fala + slide |
| 5 | ⭐ Pontos fortes — automações de teste | 6 min | Fala + slide |
| 6 | "MVP de luxo" — onde estamos, com honestidade | 3 min | Fala + slide |
| 7 | Próximos passos e fechamento | 2 min | Fala |

---

## Bloco 1 — Abertura (2 min)

**Fala:**
> "O produto da nossa plataforma de gerenciamento de TI tem nome: **LUMEN**.
> Iluminar é remover o escuro. Hoje, grande parte das decisões de mudança em TI
> ainda acontece no escuro — não sabemos exatamente o que derrubamos quando o
> disjuntor abre. O LUMEN entrega o mapa elétrico da nossa infraestrutura:
> descoberto automaticamente, validado por especialistas, auditado de ponta a ponta."

**Mensagem-chave:** não é um projeto de planilha nem um conceito — **é um produto
em operação, com dados reais, pronto para produção** (deixe essa frase para o Bloco 6).

---

## Bloco 2 — A evolução (5 min)

Linha do tempo em um slide (`git log` real — ~95 commits desde nov/2025):

| Fase | Marco | O que mudou |
|------|-------|-------------|
| **F0** — Estabelecer | Nov/2025 | Fundação: backend FastAPI + PostgreSQL, frontend Vue, autenticação AD, inventário de ativos, IPs e aplicações |
| **F1** — Estruturar | Dez/2025–Fev/2026 | Mapa de TI (clusters, namespaces, serviços técnicos e de negócio), auditoria integral, 2FA, criptografia AES-256 com crypto-lock |
| **F2** — Automatizar | Mar–Jun/2026 | Motor de reconciliação com 7 regras automáticas, **workflow de quatro olhos**, IA local (LLM on-premise) com RAG citado, integração Zabbix (webhook de alarmes) |
| **F3** — Descobrir | Jul–Out/2026 | Playbooks de coleta (vCenter, Satellite, Zabbix), correlação de ativos por BIOS UUID/FQDN, inferência por IA com confiabilidade calibrada |
| **F4** — Visualizar e operar | Nov–Dez/2026 | **Mapa de TI em grafo visual interativo** (entregue), integração **vRNI/Aria Networks** (fluxos de rede reais), automações de teste com cópia fiel do banco de produção |

**Fala:**
> "Cada fase entregou valor **em operação** — não demos um grande salto no escuro.
> O marcos de F2 e F3 já eram citados na apresentação de outubro; desde então entramos
> em F4: o grafo visual — que em outubro estava no roadmap — **está entregue**: 793
> ativos e mais de 2.050 relacionamentos de produção desenhados na tela, navegáveis
> por filtro e busca. E a descoberta ganhou um novo sentido: agora coletamos os
> **fluxos reais de rede** pelo vRNI, e não só inventário."

---

## Bloco 3 — Demonstração guiada (8 min)

Roteiro de clique (o ambiente de teste carrega dados reais de produção):

1. **Login** (30s) — AD + 2FA. *Fala: "segurança de nível institucional, login da casa".*
2. **Mapa de TI → Grafo** (2 min) — abrir `/mapa`. Buscar `pwdc02` no campo de
   busca: o sistema desenha o ativo **e seus 218 vizinhos e conexões reais**.
   *Fala: "isto não é um diagrama desenhado à mão — é a topologia viva descoberta
   das fontes. Buscou um servidor, o sistema traz o bairro em que ele vive."*
3. **Filtros do grafo** (1 min) — filtrar por tipo de relacionamento
   (`HOSPEDADO_EM`, `CONSOME`, `ACESSA_BANCO`) e por ambiente. *Fala: "o chefe de
   operações pergunta 'o que derruba se esta VM cair?' — a resposta está aqui".*
4. **Reconciliação 4-olhos** (2 min) — mostrar itens pendentes descobertos
   automaticamente (ex.: IP físico desconhecido reportado pelo vRNI), o parecer de
   2 analistas e a auditoria "antes/depois". *Fala: "a IA não decide sozinha —
   propõe, e o sistema **exige** duas assinaturas. Nem o criador pode validar o próprio item."*
5. **Auditoria** (1 min) — abrir `/audit-logs/` com correlation ID.
6. **Swagger `/docs`** (30s) — *Fala: "tudo que o front faz, a automação faz —
   a própria API é o contrato das integrações".*

**Preparação:** backend + front de teste no ar (container `cmdb-test-pg` na 5433,
backend na 8001, front na 5173 com `VITE_API_URL`), dump de produção 02/12/2026
restaurado. Ter fallback: prints dos mesmos momentos.

---

## Bloco 4 — ⭐ Pontos fortes: automações de coleta (6 min)

**Slide único com o "ciclo fechado de descoberta":**

```
vCenter ─┐                                        ┌─> Ativos com correlação
Satellite ──┤  playbooks AAP (idempotentes)  ──>   │   (BIOS UUID / FQDN: a mesma
Zabbix ────┤                                      │    VM é o MESMO ativo, sempre)
vRNI ──────┘                                      └─> Fluxos reais → relacionamentos
                                                            tipados + serviços
                                                            ↓
                                          discrepâncias → reconciliação 4-olhos
```

**Fala — os 5 argumentos:**

1. **Multi-fonte com correlação verdadeira.** vCenter conhece a VM; Satellite conhece
   o Linux; vRNI conhece o tráfego. A correlação por **BIOS UUID e FQDN** garante que
   as três fontes gravam no **mesmo ativo** — sem duplicatas, a praga de todo CMDB.
2. **Categorização de relacionamentos por tipo.** Os fluxos coletados pelo vRNI são
   classificados por porta/serviço em 8 tipos de relação — `CONSOME` (negócio limpo),
   `ACESSA_BANCO` (aplicação→banco de dados), `AUTENTICA_VIA`, `RESOLVE_DNS`,
   `BACKUP_VIA`, `GERENCIADO_POR`, `REPLICA_DE` (DR/SRM) e `HOSPEDADO_EM`. O mapa
   de dependências de negócio fica **limpo e filtrável** — o ruído de DNS e AD não
   polui o grafo, mas continua registrado.
3. **Manutenção da realidade, não só criação.** As automações **atualizam**: quando a
   VM migra de host no vCenter, o relacionamento antigo é removido e o novo criado;
   quando o IP muda, o dono do IP é transferido e o IP órfão desativado. Reexecutar
   4x ao dia é barato (janela de análise configurável, padrão 4h) e **idempotente**:
   a segunda execução não altera um único registro.
4. **Descoberta física sem invasão.** IPs de servidores desconhecidos que aparecem
   **sirvindo** na rede (e não estações de usuário — sub-redes de VDI/VPN são
   descartadas por regra) entram automaticamente no fluxo de reconciliação em
   4-olhos, com contexto: *"10.x.y.z — origem de serviçoconsumido por vm-db01 via
   TCP/1521"*. O analista de plantão recebe a tarefa pronta para investigar.
5. **Segurança por desenho.** Tokens de serviço com hash bcrypt + cache com TTL,
   dry-run global para pré-visualizar qualquer carga, tudo auditado com
   before/after e correlation ID.

**Prova numérica (pode citar):** um confronto de 13 fluxos sintéticos gerou 8
relacionamentos em 6 categorias distintas, com descrições agregadas de múltiplas
portas — e a segunda execução gerou zero mutações.

---

## Bloco 5 — ⭐ Pontos fortes: automações de teste (6 min)

**Fala:**
> "A maior diferença entre um script de integração amador e um produto: o que
> acontece quando a segunda fonte grava por cima da primeira. Nós simulamos isso
> **antes** — com dados de produção."

**Os 4 pilares (slide):**

1. **Suíte contínua: 128 testes automatizados** (120 executáveis + 8 de LDAP real).
   Cobrem autenticação/2FA, criptografia, CRUD, auditoria, integrações, IA e o
   workflow de reconciliação. Rodo completo em ~70s a cada mudança.
2. **Laboratório com dados reais**: dump da produção (02/12/2026 — 793 ativos,
   2.052 relacionamentos, 673 serviços) restaurado em PostgreSQL isolado via Docker.
   Cenários que só existem com volume real — concentração de hubs (um nó com 218
   conexões), relacionamentos multi-tipo — são testados, não imaginados.
3. **Fixtures sintéticas versionadas**: cada regra nova da integração vRNI tem um
   cenário esculpido — **VM migrada de host** (valida remoção do vínculo antigo),
   **IP transferido** (valida dono), **par SRM** (valida REPLICA_DE), origens VDI
   descartadas. O bug da sobrescrita de descrição multi-porta foi pegos **antes**
   de chegar em produção — porque testamos o contrato da API, não a nossa fé.
4. **Migrações de banco versionadas e idempotentes** (7 no histórico): um patch que
   faltou no servidor de destino foi identificado e aplicado em minutos, com guarda
   de existência (reexecutar não quebra). O mesmo princípio das coletas: **tudo que
   automatizamos pode rodar sempre, sem medo**.

**Frase de impacto:**
> "Automação de coleta sem automação de teste é uma bomba-relógio com auditoria
> bonita. Nós temos os dois lados."

---

## Bloco 6 — "MVP de luxo" (3 min) — a mensagem central

**Slide único:**

> **LUMEN está pronto para produção — e melhor do que um MVP comum.**

**Fala (tom de honestidade estratégica):**

> "Serei transparente: alguns itens do desenho inicial não estão concluídos —
> rate limiting ampliado nas rotas de login, ciclo de revogação de sessões e o
> pipeline de CI são exemplos que já estão identificados e priorizados no backlog.
> Não vou escondê-los. **Mas o que está entregue não é um MVP apertado: é um MVP
> de luxo**, por três razões:
>
> 1. **Funcional o bastante para produção**: inventário multi-fonte correlacionado,
>    mapa vivo com grafo, reconciliação colegiada auditada, IA local — tudo rodando
>    com os dados reais do ambiente durante a fase de testes;
> 2. **Qualidade estrutural**: 128 testes, migrações idempotentes, auditoria
>    integral e criptografia de nível bancário — a fundação aguenta o crescimento
>    sem reescrituras;
> 3. **Entrada segura**: o que falta para *endurecer* são reforços, não reparos de
>    fundação. Nada bloqueia a entrada em produção gradual, começando pelo CMDB
>    como fonte da verdade do inventário e o mapa para análise de impacto."

**Ponto de leitura para a gerência:** custo de oportunidade. Cada semana sem o
LUMEN em produção é uma semana de mudanças em TI tomadas sem mapa. O ganho não
é "ter um CMDB" — é **parar de descobrir impacto depois da pane**.

---

## Bloco 7 — Próximos passos e fechamento (2 min)

**Roadmap (o que vem, em ordem de valor):**
1. Piloto de operação assistida: agenda de coletas (4x/dia) + turnos de reconciliação
2. Análise de impacto "what-if" no grafo (o que derruba se este ativo cair? — já
   temos a topologia, falta o algoritmo de propagação)
3. Endurecimento contínuo: revogação de sessões, rate limiting, CI
4. Integração adicional de coleta conforme necessidade (network/SD-WAN)

**Fechamento:**
> "Antes de tocar em qualquer coisa, sabemos exatamente onde a energia vai.
> **LUMEN — o mapa elétrico da nossa TI.** Pronto para iluminar."

---

## Apêndice — Perguntas prováveis e respostas

- **"Já dá para usar?"** — Sim: dados reais carregados, fluxo de reconciliação em
  operação, migrações idempotentes. Proposta: produção gradual com piloto monitorado.
- **"O que não está pronto?"** — Endurecimento (revogação de sessão, rate limiting
  ampliado, CI). São reforços com backlog priorizado, não bloqueios de entrada.
- **"E se a coleta errar?"** — Nada errado sobrevive em silêncio: discrepâncias viram
  itens 4-olhos; abaixo de 90% de confiança só entra com dois analistas; tudo auditado.
- **"Quanto custa operar?"** — Sem licença de CMDB comercial nem tokens de nuvem;
  roda em servidor próprio. IA é LLM local (zero token).
- **"Por que não comprar um CMDB pronto?"** — Cobrir o mesmo escopo exigiria
  combinar ~4 produtos Atlassian, com dados de alarmes/IA na nuvem e sem o workflow
  de 4-olhos imposto por código. Ver `comparativo-atlassian.md`.
- **"Quem mantém?"** — Time interno; código, teste e deploy versionados (Git/AAP);
  onboarding do conhecimento já documentado em `docs/`.
