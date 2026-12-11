# Rennove NFS Manager

Sistema Django para gerenciamento de NFS-e e extração automática de XMLs diretamente do Ambiente de Dados Nacional (ADN).

## Funcionalidades

- Cadastro de empresas, certificados digitais A1 e procurações eletrônicas.
- Consulta da distribuição do ADN por NSU, utilizando certificado A1 em autenticação mTLS.
- Armazenamento dos XMLs de NFS-e recebidos do ADN no banco de dados.
- Download de todos os XMLs extraídos de uma empresa em um único arquivo ZIP.
- Relatórios Excel e PDF mantidos separadamente.
- Importação manual de XML mantida por compatibilidade, mas não é o fluxo principal.

## Variáveis de ambiente importantes

- `DATABASE_URL`: conexão PostgreSQL.
- `DJANGO_SECRET_KEY` ou `SECRET_KEY`: chave do Django.
- `DJANGO_ALLOWED_HOSTS`: hosts permitidos.
- `DJANGO_CSRF_TRUSTED_ORIGINS`: origens confiáveis.
- `CERTIFICADO_ENCRYPTION_KEY`: chave Fernet utilizada para criptografar o PFX e a senha do certificado. **Não altere essa chave depois de cadastrar certificados**, pois os dados já criptografados dependem dela.
- `ADN_BASE_URL`: opcional. Padrão de produção: `https://adn.nfse.gov.br/contribuintes`. Para homologação, use `https://adn.producaorestrita.nfse.gov.br/contribuintes`.
- `ADN_MAX_LOTES_POR_EXECUCAO`: opcional. Padrão 20 páginas por execução; cada consulta em lote pode retornar até 50 documentos. Se o limite for atingido, clique novamente em **Consultar ADN** para continuar do último NSU salvo.

## Deploy

O Render deve executar as migrações antes de iniciar o Gunicorn:

```bash
python manage.py migrate && gunicorn config.wsgi:application
```

Após o deploy, configure o certificado A1 e a procuração no Django Admin. A consulta só funcionará quando o certificado estiver válido, a chave de criptografia estiver configurada e a procuração estiver válida quando o CNPJ consultado tiver raiz diferente da raiz do certificado.

\n## Interface\n\nA navegação principal utiliza uma barra lateral responsiva, com acesso à visão geral, empresas e painel de notas/ADN. Em telas menores, a navegação passa para uma faixa horizontal no topo.\n


- Acesso interno: `/nfe-comercio/` (usuários staff).
- Consulta de NF-e recebidas pelo serviço nacional `NFeDistribuicaoDFe` (SOAP 1.2 e certificado A1 mTLS).
- Controle NSU separado por estabelecimento, com histórico de consultas e armazenamento do XML retornado.
- Filtros por fornecedor/CNPJ/chave/número, tipo de documento e período de emissão; download individual ou ZIP.
- O certificado A1 CNPJ cadastrado em um estabelecimento pode ser localizado automaticamente para outros clientes cadastrados com a mesma raiz de CNPJ (8 primeiros dígitos). O sistema bloqueia a escolha quando encontra mais de um certificado ativo e válido para a mesma raiz.
- Cadastre o A1 somente uma vez, preferencialmente no cadastro da matriz: tipo titular `Cliente`, cliente matriz e CNPJ do titular correspondente ao certificado. Não replique o mesmo PFX em cada filial.
- A distribuição oficial disponibiliza documentos de interesse recebidos nos últimos 3 meses. Para o destinatário, antes da manifestação, a SEFAZ pode fornecer somente o resumo `resNFe`; o módulo guarda e identifica esse resumo e também armazena o XML completo quando ele é efetivamente disponibilizado. A manifestação do destinatário não é enviada automaticamente.
- NF-e emitidas pela própria empresa não são entregues por esse serviço de distribuição; devem ser obtidas no emissor/ERP utilizado pela empresa.
- O controle respeita o intervalo mínimo de uma hora quando o NSU atual alcança o maior NSU disponível, conforme o Manual de Orientação ao Contribuinte.

