# Controle Inteligente de Caixa

Aplicação web para organizar fechamentos de caixa, comprovantes de depósito e movimentações individuais de bilhetes. Em desenvolvimento local, usa SQLite; quando `DATABASE_URL` está configurada, usa PostgreSQL. A API FastAPI pode ficar no Render e o frontend estático na Vercel.

## O que está implementado

- Recebimento e validação de imagens JPG, PNG e WEBP, com preservação do original.
- Leitura principal por OpenAI Responses API com imagem e saída estruturada; modelo configurável por ambiente.
- Evidência e confiança por campo, leitura de candidatos de passagens e revisão manual antes de confirmar.
- OCR local por Tesseract como alternativa explícita (`DOCUMENT_READER=tesseract`).
- Cadastro de fechamentos, depósitos vinculados e diferença entre o valor previsto e o efetivamente depositado.
- Bilhetes individuais ligados a fechamentos ou aos próprios documentos, pesquisa histórica e alertas de números que já aparecem em registros anteriores.
- Painel com filtros por período e situação de depósito, histórico diário, resumo mensal, impressão e exportação CSV/Excel.
- Backup manual baixável com uma cópia consistente do banco e as imagens originais.
- Migrações SQLite aditivas. Valores de depósito do esquema antigo são copiados para a nova tabela de depósitos; os campos antigos permanecem intactos.
- Camada compatível com SQLite e PostgreSQL, migração explícita sem apagar o SQLite e exportação de backup portátil.
- Frontend com URL da API configurada no build Vercel; CORS por lista de origens permitidas.
- Disco persistente Render para imagens e autenticação por senha compartilhada no ambiente hospedado.

Os valores extraídos são sugestões para revisão, não são confirmados até ação humana. Campos ausentes ficam vazios. Revise datas, valores e números de bilhetes na imagem original.

## Requisitos

- Windows 64 bits e Python 3.13 ou 3.15.
- O instalador procura primeiro a instalação local Python 3.15 e depois Python 3.13 em `%LOCALAPPDATA%\Python\pythoncore-3.x-64\python.exe`.
- Chave de API da OpenAI no ambiente do backend para leitura inteligente. Copie `.env.example` para `.env` e configure `OPENAI_API_KEY`; a chave não deve ser exposta no frontend.
- Para OCR local alternativo, instale Tesseract e defina `DOCUMENT_READER=tesseract`.

O ambiente atual deste projeto foi criado com Python 3.15.3. Pillow está fixado em 13.0.0 para ter binário compatível com essa versão.

## Instalar e iniciar no Windows

1. Execute `INICIAR_WINDOWS.bat` para recriar `.venv` e instalar as dependências.
2. Execute `INICIAR_SERVIDOR.bat` para iniciar o servidor.
3. No computador, abra `http://localhost:8000`.

Para abrir no celular conectado à mesma rede Wi-Fi, encontre o IPv4 do computador com `ipconfig` e acesse `http://IP-DO-COMPUTADOR:8000`. Permita o acesso na rede privada do Firewall do Windows se solicitado. Mantenha o servidor aberto enquanto o celular estiver usando o sistema.

## Integração Render e Vercel

- `render.yaml` declara a API FastAPI, o PostgreSQL e o disco de 1 GB montado em `/var/data`; as imagens são gravadas em `/var/data/uploads`.
- `vercel.json` publica uma cópia estática da interface. No projeto Vercel, defina `API_BASE_URL` com a origem HTTPS da API Render. Não coloque a chave OpenAI no Vercel.
- No Render, preencha `OPENAI_API_KEY`, `APP_ACCESS_TOKEN` e `CORS_ORIGINS` com a origem exata da implantação Vercel. O segredo de acesso é uma senha compartilhada; contas individuais e isolamento por agência ainda precisam de implementação antes de uso multiusuário.
- O Blueprint usa instâncias pagas porque o disco persistente exige um serviço web pago; o plano de 512 MB começa em US$ 7/mês e banco/disco são cobrados à parte. A criação dos recursos deve ser revisada no painel Render.

## Migrar o banco local

O script `scripts/migrate_sqlite_to_postgres.py` só aceita um PostgreSQL de destino vazio e não altera o SQLite original. Configure temporariamente a URL externa do banco com TLS em `DATABASE_URL`, a origem HTTPS da API em `MIGRATION_API_URL` e a mesma senha configurada em `APP_ACCESS_TOKEN`; permita temporariamente seu IP na lista de acesso externo do Postgres Render. Depois, execute:

```powershell
.venv\Scripts\python.exe scripts\migrate_sqlite_to_postgres.py
```

Ele copia registros e imagens; em caso de interrupção ao transferir imagens, execute novamente com `--images-only`. Após a migração, retire a permissão externa temporária e deixe o serviço Render usar a conexão interna do Blueprint.

## Testes

Com o ambiente instalado, execute:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Os testes usam imagens geradas e banco temporário; não alteram registros do banco principal.

## Dados e backup

- Banco: `controle_caixa.db`.
- Imagens originais: `uploads/`.
- Backups gerados pelo botão em Relatórios: `backups/`.
- Faça cópias periódicas e mantenha uma cópia fora do computador. O backup manual inclui banco e imagens.

As tabelas antigas são mantidas. Novas entidades incluem agências, depósitos, processamento OCR, documentos com estado de revisão, movimentações de bilhetes originadas em relatórios e trilha de eventos de criação/confirmação.

## Limites atuais

- A chamada real da OpenAI depende da chave de API. Sem chave, o app preserva a imagem para preenchimento manual e avisa que não houve leitura.
- Correção de perspectiva não está disponível; a rotação EXIF e a orientação estimada pelo Tesseract são aplicadas quando possível.
- O backup é manual. Sincronização entre computadores, autenticação de usuários e edição/auditoria completa de registros ainda precisam ser implementadas antes de uso em uma rede não confiável.
- A autenticação hospedada usa uma senha compartilhada e não substitui contas individuais, papéis de usuário ou separação de dados por agência.

# Configuração da leitura inteligente

O leitor principal usa a API oficial da OpenAI (Responses API). Copie `.env.example`
para `.env`, informe `OPENAI_API_KEY` e instale as dependências com
`python -m pip install -r requirements.txt`. A chave deve ficar somente no backend.
`OPENAI_MODEL` pode ser alterado sem modificar o código. Sem chave, a aplicação
mantém a imagem para conferência manual e informa que a leitura não foi feita;
ela não simula resultados nem chama o Tesseract automaticamente.

Para optar pelo OCR local legado, defina `DOCUMENT_READER=tesseract` e instale
Tesseract separadamente. A leitura automática fica em revisão até uma pessoa
confirmar o registro. A resposta bruta, metadados de confiança e revisão confirmada
são armazenados separadamente para auditoria.

