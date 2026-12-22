# Controle Inteligente de Caixa

Aplicação web para organizar fechamentos de caixa, depósitos, bilhetes e documentos financeiros. A API é FastAPI; o frontend é HTML/CSS/JavaScript estático. Localmente pode usar SQLite; hospedado, usa PostgreSQL do Supabase.

## Funcionalidades mantidas

- Fechamentos, depósitos vinculados e conferência do valor esperado.
- Edição e exclusão de fechamentos pelo histórico; depósitos de um fechamento excluído são preservados sem vínculo.
- Bilhetes individuais, movimentações, consulta histórica e avisos de duplicidade.
- Painel, filtros, resumo mensal, impressão e exportação CSV/Excel.
- Backup baixável e migrações SQLite aditivas.
- Leitura de comprovantes por IA, conferência e correção manual antes de salvar.
- Cópia estática do frontend para Vercel e URL de API configurada no build.

## Arquitetura gratuita

- **Frontend:** Vercel Hobby, como site estático.
- **API:** Render Free, sem disco persistente e sem banco Render.
- **Banco:** Supabase Free PostgreSQL.
- **IA:** Gemini Developer API com modelo de faixa gratuita, se disponível para a conta e região. A aplicação não muda automaticamente para OpenAI. O modo OpenAI exige habilitação explícita por `ALLOW_PAID_AI=true` e pode cobrar; mantenha `false` para não fazer chamadas pagas.

Os planos gratuitos têm limites, suspensão por inatividade, quotas e mudanças dos provedores. Render pode dormir e leva algum tempo para voltar. Supabase Free pode pausar o projeto após uma semana de baixa atividade. Vercel Hobby é para projetos pessoais e não comerciais. Consulte as páginas oficiais antes de cada implantação.

Para `gemini-3.5-flash-lite`, o Google atualmente lista entrada e saída gratuitas na faixa Free. O teto efetivo de RPM/TPM/RPD não é garantido nem fixo na documentação pública: depende do projeto e deve ser consultado em AI Studio → Rate limits. As cotas diárias reiniciam à meia-noite do Pacífico. Ao exceder a cota, o aplicativo mostra uma revisão manual, sem trocar para outro modelo pago. Mantenha o projeto Gemini sem conta de cobrança vinculada para impedir cobranças; se o Google exigir verificação que peça pagamento/cartão, deixe a IA desativada e use preenchimento manual. Consulte [preços e privacidade da faixa gratuita](https://ai.google.dev/gemini-api/docs/pricing) e [limites por projeto](https://ai.google.dev/gemini-api/docs/rate-limits).

## Leitura privada e temporária de imagens

`POST /api/documents/process` valida JPG/PNG/WEBP e limita o arquivo a 15 MB e 30 megapixels. A API lê e analisa os bytes em memória, fecha o upload ao terminar e não escreve a imagem em arquivo, banco ou log da aplicação. A interface mostra a prévia por uma URL temporária local do navegador. Ao descartar, fechar a prévia ou salvar, a URL é revogada.

A resposta da leitura fica somente no navegador durante a conferência. Quando a pessoa confirma um relatório, depósito ou movimentação, o frontend envia apenas os dados extraídos e revisados para persistência; nenhum conteúdo de imagem é enviado nessa confirmação. Campos ilegíveis permanecem vazios. Sem chave/cota de IA disponível, a pessoa pode preencher manualmente.

O provedor Gemini recebe a imagem para análise. Na faixa gratuita indicada pelo Google, o conteúdo enviado pode ser utilizado para melhorar produtos. Não envie documentos se essa condição não for aceitável. Não usamos Gemini Files API nem armazenamos a imagem no Supabase Storage. Dados textuais confirmados, evidências, confiança e metadados da leitura podem permanecer no banco para auditoria.

Documentos e imagens antigos que já existem no SQLite permanecem no computador e entram no ZIP de backup. A migração copia os registros PostgreSQL, mas não envia imagens antigas para a hospedagem. Portanto, cópias antigas não ficam disponíveis na interface online; guarde o ZIP local.

## Instalação local no Windows

O computador usado neste projeto tem Python 3.15.3; o Render usa Python 3.13 conforme `.python-version`.

```powershell
$pythonExe = "$env:LOCALAPPDATA\Python\pythoncore-3.15-64\python.exe"
& $pythonExe -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env -ErrorAction SilentlyContinue
.venv\Scripts\python.exe -m uvicorn app:app --host 0.0.0.0 --port 8000
```

Se esse caminho não existir, use o Python 3.13 instalado ou execute `INICIAR_WINDOWS.bat`, que procura primeiro Python 3.15 e depois 3.13. Abra `http://localhost:8000`. Para testar IA local, preencha `GEMINI_API_KEY` no `.env`. Sem credencial, não há chamada externa. Para OCR local legado, defina `DOCUMENT_READER=tesseract` e instale Tesseract separadamente. Depois da primeira instalação, `INICIAR_SERVIDOR.bat` inicia a API.

## Banco e migrações

O modelo mantém as entidades já presentes no projeto:

| Tabela | Conteúdo |
| --- | --- |
| `agencies` | Agências |
| `cash_reports` | Fechamentos e totais de caixa |
| `ticket_movements` | Bilhetes associados a fechamentos |
| `documents` | Metadados do documento confirmado; `stored_path` vazio para imagens novas |
| `document_ticket_movements` | Bilhetes de documentos específicos |
| `deposits` | Depósitos e vínculos |
| `ocr_processings` | Texto extraído, evidências, revisão e metadados do leitor |
| `audit_log` | Eventos de alteração |

Não há tabelas de usuários nem categorias no esquema atual. O acesso online fica restrito ao usuário Supabase configurado em `APP_OWNER_USER_ID`; não há cadastro público nem compartilhamento entre contas.

O SQL inicial e aditivo está em [`migrations/202612160001_initial_schema.sql`](migrations/202612160001_initial_schema.sql). Pode ser executado pelo SQL Editor do Supabase. A inicialização da API também verifica/cria tabelas e colunas de forma idempotente, sem apagar tabelas ou registros. `DATABASE_URL` usa TLS por padrão (`DATABASE_SSLMODE=require`).

Antes de importar o SQLite, o script cria um ZIP em `backups/` com uma cópia consistente do banco e a pasta `uploads/`, quando ela existir. O destino PostgreSQL precisa estar vazio nas tabelas do projeto; se houver dados, o script para sem sobrescrever. O banco SQLite original e os arquivos de imagem nunca são removidos ou reescritos.

```powershell
$env:DATABASE_URL = "postgresql://..."
.venv\Scripts\python.exe scripts\migrate_sqlite_to_postgres.py
```

## Variáveis de ambiente

### Render (backend)

| Variável | Uso |
| --- | --- |
| `DATABASE_URL` | URI PostgreSQL do Supabase, mantida secreta no Render |
| `DATABASE_SSLMODE` | TLS do PostgreSQL; padrão `require` |
| `SUPABASE_URL` | URL do projeto para autenticação |
| `SUPABASE_ANON_KEY` | Chave pública de autenticação, mantida no backend por simplicidade |
| `APP_OWNER_USER_ID` | UUID do único usuário Supabase autorizado |
| `REQUIRE_AUTH` | `true` em produção |
| `CORS_ORIGINS` | Origens exatas Vercel liberadas, separadas por vírgula |
| `DOCUMENT_READER` | `gemini`, `tesseract` ou `openai` |
| `GEMINI_API_KEY` | Chave da API Gemini; somente backend |
| `GEMINI_MODEL` | Padrão `gemini-3.5-flash-lite`; verifique faixa grátis vigente |
| `ALLOW_PAID_AI` | `false`; OpenAI não é chamada sem mudar explicitamente para `true` |
| `OPENAI_API_KEY`, `OPENAI_MODEL` | Somente se habilitar conscientemente a integração paga |

### Vercel com FastAPI e frontend na mesma origem

| Variável | Uso |
| --- | --- |
| `DATABASE_URL` | Conexão PostgreSQL do Supabase com TLS |
| `SUPABASE_URL` | URL do projeto Supabase |
| `SUPABASE_ANON_KEY` | Chave pública do projeto Supabase |
| `APP_OWNER_USER_ID` | UUID do usuário autorizado no Supabase Auth |
| `GEMINI_API_KEY` | Chave Gemini usada somente no servidor |
| `DOCUMENT_READER` | `gemini` |
| `GEMINI_MODEL` | Modelo Gemini disponível na sua conta |
| `ALLOW_PAID_AI` | `false` |
| `CORS_ORIGINS` | Origens externas autorizadas, caso necessárias |

O preset FastAPI usa `app.py` como entrada e atende a interface e as rotas `/api` no mesmo domínio. A autenticação e o PostgreSQL são obrigatórios na Vercel. Não é necessário definir `API_BASE_URL` nesse modo. Chaves de IA e do banco ficam no servidor.

O limite de imagem na Vercel é 4 MB para respeitar o limite de corpo das Functions. O processamento usa memória. O download de backup também está sujeito ao limite de resposta da plataforma.

## Configuração dos serviços

1. **Supabase:** crie um projeto Free sem selecionar upgrade ou extras pagos. No SQL Editor execute a migration inicial. Copie a connection string PostgreSQL de conexão externa (use o pooler Supavisor apropriado à sua rede/IPv4, com TLS). Crie manualmente a conta de acesso em Authentication → Users; copie seu UUID. Free inclui 500 MB de banco, 5 GB de saída, 50 mil MAUs e até dois projetos ativos, sujeito às condições atuais do plano.
2. **Render:** importe o Blueprint `render.yaml` pela branch `codex/render-vercel`; o serviço está configurado como Free e com `autoDeployTrigger: off`. Não crie Postgres nem disco no Render. Preencha as variáveis listadas acima. Use URL, anon key e UUID da conta Supabase, além da string de conexão. Escolha uma chave/modelo Gemini apenas se a conta mostrar faixa gratuita ativa. Não habilite método de pagamento ou upgrade.
3. **Vercel:** importe a branch `codex/render-vercel`, selecione FastAPI e use a raiz do repositório. Em Settings → Build and Deployment, remova comandos de build, instalação e diretório de saída personalizados da configuração estática anterior. Cadastre as variáveis da tabela acima em Production e faça um novo deploy. Verifique `/api/health`, o login e a interface em `/`.
4. **Frontend separado com Render:** se preferir manter a API no Render, o script `node scripts/build_vercel.mjs` ainda gera o frontend estático com `API_BASE_URL` HTTPS. Nesse modo, configure o projeto Vercel para executar esse script e usar `dist` como saída. No Render, libere em `CORS_ORIGINS` a origem exata do frontend.
5. **Inicialização:** a aplicação cria e atualiza o esquema de forma aditiva. Para migrar dados existentes, configure a URL PostgreSQL na máquina local e execute o comando acima antes de apontar o frontend ao novo serviço.

Não publique o `.env`, não compartilhe connection strings e não coloque chaves no Vercel. O Render Free dorme após inatividade e usa filesystem efêmero; dados permanentes ficam apenas no Supabase. Exceder limites gratuitos pode suspender o serviço ou impedir builds. Não foi configurado nenhum serviço externo nesta branch.

## Testes

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Os testes de integração PostgreSQL requerem `TEST_DATABASE_URL`; leitura IA real requer uma chave do provedor e usa a quota disponível. Testes automatizados devem usar mocks para IA e não consomem quota. Não use dados reais em testes.
