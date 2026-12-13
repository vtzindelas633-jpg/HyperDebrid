# HyperDebrid v2.2.1 — Silo Hybrid Edition

**Maximum Speed. Maximum Stability. Maximum Availability.**

Servidor pessoal de BitTorrent e reprodução direta para o Stremio. Usa Comet para procurar publicações por IMDb, libtorrent para obter e verificar as peças e o HyperStream Engine para entregar o vídeo por HTTP. O painel e o add-on estão em português brasileiro. Não requer assinatura de debrid.

Use somente arquivos que você possa baixar e redistribuir. O cliente BitTorrent também envia peças aos peers e expõe o IP público da VPS. Confirme as regras da hospedagem e os direitos de cada obra. O software não verifica licenças de conteúdo.

## v2.2.1 • Busca e reprodução

O add-on compartilha a consulta entre clientes do mesmo título. Comet, o catálogo autorizado e os indexadores diretos podem responder em paralelo. Assim que há candidatos utilizáveis, o servidor dá aos demais provedores entre 50 e 180 ms para complementar a lista. Sem resultado, aguarda até cinco segundos ou o limite configurado, o que for menor. A busca em curso continua com limites de tempo e concorrência. Abra novamente o título para receber candidatos tardios. O Stremio também pode manter sua própria cópia.

O SQLite guarda até 128 listas, condicionadas ao prazo e à configuração das fontes. Metadados do Archive ausentes são consultados novamente. Uma lista expirada pode ser servida por mais 30 segundos durante a atualização. O diagnóstico manual espera o resultado completo. Falhas repetidas suspendem temporariamente cada provedor. O histórico de taxa e tempo de metadados pesa por até sete dias dentro da categoria de disponibilidade. Continuam valendo o filtro Full HD, a preferência PT-BR e a validação com FFprobe.

### TorrServer Silo.3 opcional

O [código oficial](https://github.com/YouROK/TorrServer/tree/5e9eb50daf1d4ff01ab02e132ccd4f99a98dc09a) avisa que o Silo está em desenvolvimento inicial. A versão estável indicada pelo GitHub durante a avaliação foi MatriX.152, de outra linha de API. Não foi assumida equivalência dos protocolos. A integração usa somente [Silo.3](https://github.com/YouROK/TorrServer/releases/tag/Silo.3), baixado diretamente da publicação oficial. O binário não é distribuído neste repositório.

O Termux verifica o SHA-256 fixado em `scripts/silo.sh` antes da execução, confere a versão e continua com libtorrent se o download ou a verificação falhar. Reserve cerca de 40 MB adicionais. **O libtorrent continua padrão** pelo menor custo e menor tempo até o quadro nos testes locais. Para experimentar, defina `SILO_ENABLED=true` em `data/android.env` e execute `bash scripts/cloud.sh restart`. Para desativar, mude para `false` e reinicie. No Docker o padrão continua sendo libtorrent. Essa opção é independente das chaves e do link de instalação.

O HyperCloud inicia o binário nativo fora do PRoot somente com demanda. A API usa loopback em 18091 e credencial privada gerada localmente. O tráfego P2P do Silo usa 6883 e o libtorrent mantém a porta 6882. A primeira configuração pode exigir um reinício do Silo. Há um limite de quatro partidas consecutivas antes de uma pausa de 90 segundos. O processo termina após o uso ou perda do sinal periódico. O cache de peças do Silo em RAM é de 32 MiB, com 16 conexões estabelecidas por torrent, dois processadores lógicos e meta flexível de 96 MiB para o runtime Go. O RSS total pode ser maior.

O libtorrent obtém os metadados. A integração usa login de proprietário, configuração e lista de bloqueio da API oficial, envio temporário do torrent saneado e leituras HTTP 206 por hash e índice. O Silo pode fornecer peças de uma reprodução nova por vez, sem Archive, cache prévio, padding ou peças acima de 4 MiB. O libtorrent fica em modo de envio durante esse transporte. O HyperDebrid verifica BTIH, layout, intervalo e SHA-1 das peças antes do cache comum. A contingência libera o recebimento pelo libtorrent para o mesmo hash. Nenhuma troca de arquivo após o início do vídeo. O Silo não resolve por si só a ausência de metadados ou peers.

[Resultados, método e limites da v2.2.1](docs/validacao-2.2.1.md)

## Recursos preservados da v2.2.0

- O libtorrent escuta no IPv4 da rota UDP, porta 6882. Sem IPv4 local detectado, usa loopback até a rota voltar. O supervisor do Android recria o processo gerenciado quando muda o IP. A sessão Linux reconfigura os sockets, preservando os handles. Com zero nós DHT há até três tentativas de recuperação com espera crescente. Um IP novo ou nós ativos reiniciam o contador. Após seis falhas rápidas de um serviço gerenciado, o supervisor faz uma pausa de cinco minutos.
- A busca favorece o cache concluído, seguido por HTTPS com peças verificadas recentemente, transferências observadas, metadados e fontes desconhecidas. Dentro de cada grupo entram idioma, codec, tamanho, peers, velocidade, histórico e tempo até o primeiro envio. Seeders anunciados não comprovam que a fonte está online.
- Ao abrir um título, o motor ocioso pode consultar metadados de um magnet em modo sem download de vídeo por até seis segundos, no máximo uma vez a cada 20 segundos. Isso pode anunciar o IP ao swarm antes do clique. A busca compartilha consultas simultâneas pelo mesmo identificador.
- Ao reproduzir, até duas alternativas compatíveis são preparadas em paralelo. A segunda começa após 350 ms se necessário. Havendo uma terceira candidata, a primeira tem até nove segundos para abrir espaço para ela. O perfil Android mantém um download de vídeo por vez. A primeira resposta válida trava a escolha do arquivo para HEAD, GET e buscas por posição com o mesmo link.
- O FFprobe processa um cabeçalho por vez. As dimensões e o codec validados ficam no SQLite por hash e índice. Cada peça HTTPS é verificada antes de entrar no libtorrent, mesmo quando o intervalo cruza arquivos. O buffer inicial varia de 256 KiB a 1 MiB, sujeito ao tamanho das peças e ao cabeçalho. Um salto pode cancelar uma leitura HTTPS distante quando existe apenas um leitor.
- Não houve transcodificação adicional. As limitações de codec, rede e execução em segundo plano continuam valendo. A proteção SSRF, o domínio HTTPS, a assinatura dos links e as chaves existentes foram mantidos.

## Diagnóstico de reprodução

Desde a v2.1.0, o servidor prioriza leitores, reaproveita vagas de tarefas antigas sem dados e libera a preparação quando o cliente desconecta. O motor solicita novamente metadados corrompidos e aguarda a gravação das peças antes do FFprobe. O supervisor publica um horário em `data/ready` após verificar as respostas de saúde. Um marcador vazio ou antigo não comprova que os serviços estão ativos.

**Sob demanda** indica descoberta. Metadados e contagens de seeders não garantem transferência. **Transferindo** exige tráfego observado. **Cache disponível** indica conclusão pelo libtorrent. A interface omite fontes em falha recente. O Archive depende de HTTPS público, intervalos corretos e peças íntegras. Um tracker pode estar inacessível mesmo com o vídeo disponível via HTTPS. Sem dados verificados, espaço suficiente ou formato compatível, o servidor ainda pode devolver 503. Veja a fase da falha nos diagnósticos e confira a reserva de armazenamento. Testes Linux e ARM64 não substituem testes físicos no Galaxy A32 e na TV.

## Atualizar da v2.2.0 no Termux ARM64

O atualizador solicita a parada do supervisor e aguarda a confirmação. Execute na instalação existente.

```sh
cd ~/HyperDebrid && git fetch origin tag v2.2.1 && bash -c "$(git show v2.2.1:scripts/update-termux.sh)"
```

Nos commits oficiais v2.1.0 e v2.2.0, o atualizador aceita o ajuste local não preparado para commit em `hyper/engine.py` que troca a interface de escuta para IPv4 via UDP ou `lan_address` na porta 6882. Guarda a cópia e o diff em `backups/`, volta à árvore original durante a troca e repõe a cópia local no rollback. O teste usou uma alteração equivalente em clone descartável Linux com um lançador de teste no lugar do Termux. A edição exata do celular não estava disponível. Se houver outras alterações rastreadas ou o padrão não for reconhecido, a atualização para antes de desligar o serviço.

O Git baixa a tag antes de trocar os arquivos. O atualizador recusa alterações locais em arquivos rastreados, salva a revisão e cria um backup privado em `backups/`. Só então muda o código e inicia o supervisor em segundo plano. Funciona também em um clone da tag antiga com HEAD destacado. A distribuição hypercloud, o ambiente Python e o FFmpeg são reutilizados. A lista de dependências é a mesma. A URL pública, o manifesto, as chaves do add-on e a base SQLite permanecem válidos.

O backup exige espaço para o banco e as configurações. Inclui o código em formato Git bundle, `data.tar` com SQLite, chaves e certificados em data, o .env existente, ~/.acme.sh, ~/.config/Jackett e dados do Comet em /app/data da distribuição hypercloud. Arquivos externos em outros caminhos ou distribuições continuam no lugar e não entram na cópia. Os vídeos em data/files são reaproveitados sem duplicação. Exclusões posteriores de cache não são reversíveis pelo backup. Guarde o diretório de backup como segredo, de preferência também em mídia privada criptografada.

Sem confirmação de saúde do HyperDebrid e do Comet local em até 150 s, o script solicita a parada e volta ao código anterior se a parada for confirmada. Isso evita executar dois servidores no mesmo banco. Em caso de falha de parada, confira a sessão e data/host.log. O rollback preserva as chaves e os dados correntes. A versão anterior volta ao funcionamento em primeiro plano. Para recuperar um arquivo corrompido, pare os serviços, extraia data.tar em uma pasta privada separada e restaure apenas o arquivo necessário. Para SQLite, mantenha juntos banco, WAL e SHM da mesma cópia. O backup não restaura a zona DNS.

| Ação no diretório ~/HyperDebrid | Comando |
|---|---|
| Iniciar | `bash scripts/cloud.sh start` |
| Parar | `bash scripts/cloud.sh stop` |
| Reiniciar | `bash scripts/cloud.sh restart` |
| Consultar saúde | `bash scripts/cloud.sh status` |
| Aplicar a versão fixada neste atualizador | `bash scripts/cloud.sh update` |
| Restaurar a revisão anterior | `bash scripts/cloud.sh rollback` |

O modo clássico `bash scripts/termux.sh` continua disponível. Em Linux, faça o backup com o serviço parado, atualize o clone e execute `docker compose up -d --build` sem excluir volumes. No Docker, a recuperação é feita pelas políticas do Compose. O supervisor de processos, o DuckDNS e o acme.sh abaixo são específicos do Termux.

## Quando o Stremio não mostrar opções

1. Abra **Configurações → Configurar fontes autorizadas → Verificar indexadores** no HyperCloud. Confira se Jackett ou Prowlarr responde. A URL e a chave existentes vêm do ambiente. Selecione somente indexadores autorizados e salve. A seleção controla a busca direta. Para restringir também o Comet, use as listas explícitas no ambiente do Comet.
2. Em **Diagnósticos**, use **Abrir último relatório** após abrir o título no Stremio. Para repetir sem aguardar o cache do HyperDebrid, use **Testar busca** com um IMDb de filme ou com a temporada e o episódio, por exemplo `tt1234567:2:3`. Essa ação consulta fontes sem iniciar downloads e sem criar links de reprodução. O Comet e os indexadores podem manter caches próprios.
3. Veja quantos registros vieram de cada consulta, as falhas e a lista de descartes por origem e posição. Confira as fontes aceitas, os metadados disponíveis, peers observados e seeders declarados. O servidor apresenta até 24 opções por consulta. O diagnóstico reflete a última busca do servidor e não contém chaves de acesso.
4. Com zero registros brutos, verifique o acesso do servidor aos indexadores e a disponibilidade da obra no catálogo autorizado. Um provedor que responde com uma lista vazia não informa necessariamente seu motivo interno. Com resultados descartados, confira se a publicação tem hash utilizável, identidade compatível e evidência de Full HD. Se o vídeo não abrir, consulte também **Diagnóstico dos torrents**.

### HyperSearch e HyperAvailability

O Comet continua em paralelo com a biblioteca e os catálogos autorizados. Se houver URL, chave, busca ativa e IDs explícitos no ambiente, a busca complementar consulta diretamente os indexadores indicados. Com uma lista vazia, a busca direta aguarda a seleção pelo assistente. A lista do assistente persiste no SQLite. Reutilize os segredos atuais. Não há nova chave do HyperDebrid ou de um serviço pago. Um Jackett ou Prowlarr externo precisa estar acessível também ao HyperDebrid.

- A busca complementar consulta IMDb, até quatro variantes de título e, em séries, também SxxExx. Confere IDs ou título normalizado e ano quando disponíveis. O cache de títulos dura 24 h. Cadastre até três bases de metadados compatíveis com Stremio em `TITLE_URLS` separadas por vírgula. Com o Cinemeta padrão, consultas por título podem enviar o IMDb ao Cinemeta e ao Wikidata para recuperar nomes originais, em português e alternativos. Use `WIKIDATA_TITLES=false` para desligar o segundo ou `TITLE_URLS=` para desativar ambos. Os catálogos podem omitir traduções ou limitar consultas.
- A busca direta utiliza BTIH v1 ou magnet e não segue links de download arbitrários. Para resultados que só oferecem uma URL de torrent, use o resolvedor do Comet ou um .torrent autorizado em data/torrents. Um nome de arquivo sem IMDb pode ser associado pelo título interno. Para um pacote, use por exemplo `tt1234567.torrent` ou `tt1234567:2.torrent`. A seleção do episódio exige numeração reconhecível. O servidor não escolhe um episódio por ordem alfabética.
- O painel permite adicionar itens públicos autorizados do Archive. O catálogo padrão inclui [Big Buck Bunny](https://archive.org/details/big_buck_bunny_1080p_stereo), [Sintel](https://archive.org/details/sintel_202604), [Tears of Steel](https://archive.org/details/tears-of-steel_202610) e [Elephants Dream](https://archive.org/details/elephants_dream.2006en1920x1080.10bit.flac.5.1), projetos abertos da Blender Foundation e seus realizadores. Consulte os créditos e as licenças das obras originais. Uma configuração ARCHIVE_ITEMS preexistente substitui os padrões, inclusive se contiver apenas o primeiro filme. Para manter a configuração e acrescentar os outros três, cole no assistente os pares abaixo.

```text
tt1727587=sintel_202604 tt2285752=tears-of-steel_202610 tt0807840=elephants_dream.2006en1920x1080.10bit.flac.5.1
```

- **Cache** significa que o conteúdo correspondente foi verificado pelo libtorrent. **Sob demanda** indica uma publicação identificada, ainda sujeita à disponibilidade de dados e à validação por FFprobe. Uma contagem desconhecida não equivale a zero. A busca exclui fontes com zero seeders declarados sem dados, peers ou web seed conhecidos, arquivos incompatíveis detectados e tentativas recentes malsucedidas. O fallback preserva resolução, idioma e marcadores técnicos antes de fixar a fonte. A indisponibilidade de todas as alternativas não pode ser resolvida localmente.
- O assistente usa `GET/PUT /admin/providers`, `GET /admin/search` e `POST /admin/search/{id}`, com a chave administrativa. A resposta identifica falhas de transporte, posição das rejeições e disponibilidade observada. Há limites de 16 indexadores por serviço, 500 registros por resposta de pesquisa remota e 150 candidatos únicos por título. O Android mantém até 16 consultas na memória. O cache de referências locais no SQLite considera até 128 títulos recentes.

### Comparação reproduzível

| Mesmo conjunto local | v1.2.0 | v2.0.0 |
|---|---:|---:|
| Consultas com opção no add-on | 3/7 | 7/7 |
| Transferências completas conferidas byte a byte | 2/7 | 7/7 |

O teste usa duas amostras autorizadas, um episódio avulso e quatro casos de um pacote com duas temporadas. Os episódios são cenários de laboratório com IDs de teste e trechos reutilizados. O primeiro trecho vem de Big Buck Bunny (Blender Foundation, CC BY 3.0) em 1920×1080. O segundo foi reduzido de [Sintel](https://archive.org/details/Sintel) (Blender Foundation, CC BY 3.0) para 1920×818 somente na preparação do teste. O material não é distribuído no repositório. O benchmark mede recuperação de casos conhecidos, não a cobertura geral do Jackett ou de uma coleção comercial.

Com as dependências de desenvolvimento e os dois trechos MP4 autorizados, execute o mesmo script da v2 em dois ambientes de importação. Os caminhos de exemplo pressupõem execução na raiz do clone v2.

```sh
git worktree add --detach ../hd120 v1.2.0
PYTHONPATH=../hd120 .venv/bin/python tests/coverage_live.py primeiro.mp4 segundo.mp4
PYTHONPATH=. .venv/bin/python tests/coverage_live.py primeiro.mp4 segundo.mp4
```

O teste usa sessões BitTorrent reais em loopback. Compara o hash do pacote entre rodadas no log, verifica respostas HTTP 206, compara os bytes e reabre o cache sem seeder quando todos os casos passam. Separadamente, a [matriz de reprodução externa](https://github.com/vtzindelas633-jpg/HyperDebrid/actions/runs/49133371914) consultou o Archive e decodificou 24 quadros de cada um dos quatro filmes, com seeks. Essa prova externa não faz download integral das quatro obras. O teste do Comet usa o projeto original com servidores locais de contrato para Jackett e Prowlarr. Não houve teste físico desta versão na TV ou no Galaxy A32 nem acesso à biblioteca particular do usuário.

### HyperRecovery e HyperRAM

O supervisor verifica os processos gerenciados, aplica espera crescente após falhas e tenta recuperar serviços sem resposta após quatro verificações consecutivas. O controle de instância e a verificação da porta evitam iniciar uma segunda cópia. Um serviço que já estava rodando fora do supervisor continua sob controle do proprietário original. O Comet integrado continua no loopback. Instâncias em COMET_URLS são apenas monitoradas.

Para o Jackett, preserve SCRAPE_JACKETT, JACKETT_URL e JACKETT_API_KEY. Mantenha a interface administrativa restrita ao loopback. Com a busca ativa e endereço 127.0.0.1 ou localhost, o supervisor pode iniciar o Jackett por uma das opções abaixo.

- Defina `JACKETT_EXEC=/opt/Jackett/jackett` em data/android.env se esse executável já estiver na distribuição hypercloud.
- No lado do Termux, são reconhecidos `~/.local/bin/hyper-jackett` e `~/Jackett/jackett`, nessa ordem. Para uma instalação em outra distribuição, crie o primeiro arquivo como script executável que use `exec` com o comando atual em primeiro plano e repasse os argumentos. Também é possível exportar HYPER_JACKETT com o caminho do executável antes do início. Mantenha o mesmo usuário e diretório de configuração. Encerre a sessão antiga ao transferir o controle. O Jackett precisa aceitar --NoRestart e --NoUpdates.
- Sem executável conhecido ou em uma máquina externa, a saúde HTTP aparece no painel, mas a inicialização e a recuperação continuam externas.

O perfil móvel restringe threads e arenas de memória, usa uma vaga de download e reduz dinamicamente o limite de conexões em repouso, sob pressão de memória, CPU alta ou temperatura de CPU/SoC a partir de 75 °C. Aplica ajustes de GC ao Jackett que ele inicia. A disponibilidade de métricas depende do Android. O wake lock dura a sessão. O Android pode encerrar toda a árvore de processos, caso em que será necessário iniciar novamente. Não há garantia de menor temperatura ou de funcionamento permanente.

### HyperDNS e HTTPS na rede doméstica

Preserve PUBLIC_URL, TLS_CERT e TLS_KEY de data/android.env. Para uma URL https://NOME.duckdns.org:3000, o endereço da rota privada tem precedência sobre LAN_IP por padrão. A mudança religa o HyperDebrid ao endereço novo e mantém o domínio. Use AUTO_LAN=false para fixar LAN_IP ou HYPERDNS=false para manter um atualizador externo. Não encaminhe a porta 3000 no roteador. O acesso administrativo Android recusa origens fora do IPv4 privado ou loopback.

- A atualização envia explicitamente apenas IPv4 das faixas privadas RFC 1918. O IP público nunca é solicitado como alternativa. Uma VPN ou rede móvel também pode fornecer IP privado. Recomenda-se delimitar a rede com `HOME_CIDR=192.168.1.0/24`, adaptado ao roteador. A seleção pela rota não comprova o SSID. Alguns roteadores bloqueiam respostas DNS com IP privado. Confira o DNS local e o tempo de propagação.
- O instalador procura o token DuckDNS já salvo em ~/.acme.sh/account.conf. Se ausente, o responsável pode gravar o token existente em `data/DUCKDNS_TOKEN` com permissão 600. Use `(umask 077; read -rs -p 'Token DuckDNS ' token; printf '%s' "$token" >data/DUCKDNS_TOKEN; chmod 600 data/DUCKDNS_TOKEN)` e reinicie. Não inclua o token na linha de comando, em capturas ou no Git. O monitor registra somente a confirmação da API, sem afirmar que o DNS da TV já atualizou.
- A renovação requer acme.sh já instalado no Termux, OpenSSL com -checkhost, configuração salva de DNS-01 dns_duckdns para o domínio exato, credenciais válidas e caminhos dos dois arquivos sob /srv/data/. A integração suporta o diretório padrão RSA ou ECC e respeita o agendamento salvo. Ao restarem menos de 30 dias, verifica a renovação a cada 12 h enquanto ativo. Os arquivos novos precisam ter domínio, validade e chave compatíveis. A mudança do par reinicia o servidor de mídia e pode exigir retomada por Range. Hooks de deploy preexistentes do acme.sh continuam sendo executados. Certificados externos ou curingas podem exigir a rotina de renovação existente.

### HyperBoost e HyperBuffer

A fila acorda ao receber trabalho. O ranking favorece cache completo, disponibilidade medida, PT-BR e H.264. Resultados anteriores podem ser usados por mais 30 s enquanto a busca é atualizada. O transporte HTTPS separa pools por hostname com IP validado. O motor prioriza de 1 a 12 MiB à frente conforme a taxa do BitTorrent e do Archive, variação de velocidade e demanda HTTP. Novas tentativas de leitura usam peças verificadas. Não há transcodificação. No painel, a velocidade é a de entrega HTTP, o buffer corresponde aos bytes contíguos disponíveis no servidor (amostra de até 16 MiB durante download) e o início mede o primeiro bloco solicitado a partir do byte zero. Esses dados não medem o buffer ou o primeiro quadro exibido pela TV.

### Medições locais da v2.2.0

Medianas de três execuções alternadas por cenário, revisão `2dade66` contra `0d015f7`, Linux, mesmo trecho autorizado de Big Buck Bunny (4.319.669 bytes), um seeder em loopback e uma vaga de download. A revisão posterior alterou a nova tentativa de leitura de cabeçalhos incompletos. Cada execução conferiu o SHA-256 do arquivo recebido e os bytes do Range no cache. Não houve falhas nas 12 transferências. TTFB é o intervalo da requisição até o primeiro corpo ASGI. A medição de metadados inclui a fila e usa amostragem de 150 ms. A vazão inclui a espera inicial. CPU representa segundos do processo e RSS inclui o seeder e o cliente de teste.

| Cenário | Versão | Metadados | TTFB | MiB/s | CPU (s) | Pico RSS (KiB) | TTFB no cache |
|---|---|---:|---:|---:|---:|---:|---:|
| Fonte saudável | 2.1.0 | 0,606 s | 0,968 s | 4,13 | 0,209 | 87.832 | 4,0 ms |
| Fonte saudável | 2.2.0 | 0,605 s | 0,782 s | 4,51 | 0,387 | 85.948 | 15,2 ms |
| Primeira fonte sem peers | 2.1.0 | 10,488 s | 10,918 s | 0,38 | 0,491 | 87.912 | 5,5 ms |
| Primeira fonte sem peers | 2.2.0 | 0,604 s | 0,795 s | 3,05 | 0,245 | 85.784 | 14,9 ms |

O maior ganho ocorreu na troca de fonte. A preparação concorrente tem custo. Na fonte saudável, o tempo de CPU aumentou e o acesso ao cache ficou alguns milissegundos mais lento. A amostra é pequena e não mede consumo de bateria. Para reproduzir, use o mesmo MP4 1080p autorizado em `PYTHONPATH=. python tests/speed_live.py /caminho/video.mp4` e repita com o argumento adicional `miss`. Para testar a referência, substitua o caminho em PYTHONPATH por uma árvore da v2.1.0 e mantenha o mesmo script.

### Reprodução via HTTP e fontes externas

[Comparativo das duas versões](https://github.com/vtzindelas633-jpg/HyperDebrid/actions/runs/49171161836) na revisão `e2bcfd5`. Uma execução de cada versão por filme no mesmo runner Linux, v2.1.0 primeiro, com diretórios vazios separados. O teste inclui o processo FFmpeg e a requisição HTTP a um servidor Uvicorn em loopback. A busca do add-on é medida separadamente. O primeiro quadro é a conclusão da decodificação de um quadro em memória. CPU e RSS são do processo Python com libtorrent até esse momento. A ordem pode favorecer a segunda execução por caches externos. Redes, peers e a carga do Archive variam.

| Filme | Busca 2.2 (s) | TTFB 2.1 → 2.2 (s) | Primeiro quadro 2.1 → 2.2 (s) | CPU 2.1 → 2.2 (s) | RSS 2.1 → 2.2 (KiB) |
|---|---:|---:|---:|---:|---:|
| Big Buck Bunny | 0,335 | 1,908 → 1,026 | 1,936 → 1,055 | 0,083 → 0,090 | 103.060 → 100.604 |
| Sintel | 0,311 | 0,841 → 0,357 | 0,867 → 0,385 | 0,069 → 0,054 | 105.212 → 99.764 |
| Tears of Steel | 0,571 | 1,122 → 0,450 | 1,155 → 0,480 | 0,090 → 0,039 | 103.692 → 97.708 |
| Elephants Dream | 0,722 | 5,391 → 4,402 | 8,056 → 7,111 | 0,875 → 0,916 | 109.364 → 102.360 |

Os quatro filmes passaram pelos testes de Range, avanço, retorno e 24 quadros. A v2.2.0 também transferiu Big Buck Bunny (322.866.076 bytes) e Sintel (184.792.866 bytes) integralmente, com SHA-1 e decodificação completa. A vazão dessas leituras após os testes de seek foi de 31,81 e 8,44 MiB/s respectivamente, incluindo peças já armazenadas. Somente Sintel teve os peers desabilitados. Nos outros três testes a DHT registrou 57, 77 e 103 nós na porta 6882. Elephants Dream excedeu cinco segundos e apresentou erro 5xx em uma revisão intermediária. O resultado final não estabelece uma taxa de travamentos em sessões reais. O laboratório não mediu Wi-Fi do usuário, bateria, PRoot ou tela da TV.

A [validação do motor](https://github.com/vtzindelas633-jpg/HyperDebrid/actions/runs/49171161748) incluiu 61 testes, recuperação em Linux ARM64, segurança e Docker. O cenário local com dois clipes e cinco episódios controlados verificou sete arquivos e a reabertura sem seeder.

### Histórico de medições da v1.2.0

Três execuções por versão no mesmo ambiente Linux, com libtorrent, SQLite, FFprobe e o MP4 autorizado de Big Buck Bunny no disco. A primeira requisição inclui busca local, rechecagem do torrent, análise do arquivo e leitura de 64 KiB. Cada rodada também mede 80 buscas e 80 seeks conferidos byte a byte no cliente ASGI local. A tabela mostra medianas entre as rodadas. Para reproduzir, use o mesmo tests/benchmark.py com PYTHONPATH apontando para cada revisão e passe o caminho do MP4 com 1080p no nome.

| Etapa | v1.1.1 | v1.2.0 |
|---|---:|---:|
| Primeira resposta | 1.978,49 ms | 768,80 ms |
| Busca em cache | 6,80 ms | 4,73 ms |
| Seek em cache | 9,22 ms | 5,68 ms |

Essas medições não incluem Wi-Fi, busca remota, TLS nem a TV. O teste externo de transferência completa usou o proxy do laboratório, confirmou SHA-1 e decodificou 14.315 quadros. O [teste direto no GitHub Actions](https://github.com/vtzindelas633-jpg/HyperDebrid/actions/runs/49128261443) verificou o Archive, o HTTP 206 e a decodificação. Em laboratório, o acme.sh renovou por DNS-01 contra Pebble com servidor TXT local substituindo o provedor. A alteração de IPv4 foi exercitada com entradas controladas e transporte de teste. Não houve alteração do DuckDNS público, emissão pela Let's Encrypt de produção ou teste físico no Android e na TV.

No Stremio reabra **Big Buck Bunny (2008)**, IMDb `tt1254207`. Selecione **Internet Archive • Sob demanda** ou a cópia em cache. A URL antiga de um resultado do Comet pode continuar apontando para outro hash. Não é preciso trocar a chave do add-on se o endereço do servidor permanece igual.

### Metadados e fontes autorizadas

- Para usar um arquivo local, salve o .torrent autorizado em `~/HyperDebrid/data/torrents/` no Termux ou em `/data/torrents/` dentro do volume do Docker. Reinicie o serviço. Um arquivo como `tt1234567.edicao.torrent` também aparece na busca do respectivo IMDb quando há um vídeo com nome e resolução compatíveis. Em séries use o prefixo completo, por exemplo `tt1234567:1:2.torrent`. Com qualquer nome, o motor pode reutilizar os metadados para o mesmo BTIH de um resultado do Comet. Limites de 128 arquivos, 4 MiB por arquivo e 32 MiB de metadados locais. Os arquivos locais sozinhos não fornecem os bytes do vídeo.
- Uma das edições padrão é [Big Buck Bunny 1080p](https://archive.org/details/big_buck_bunny_1080p_stereo), © Blender Foundation, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). O torrent contém mais de uma cópia, cerca de 646 MB no total. Garanta espaço para o pacote e a reserva de disco. O player pode começar enquanto o download continua.
- Defina `ARCHIVE_ITEMS=tt1254207=big_buck_bunny_1080p_stereo` em `data/android.env` ou `.env` para escolher o mapeamento. Para mais itens, separe os pares IMDb=identificador por espaços. No Compose coloque o valor inteiro entre aspas quando incluir espaços. Um valor vazio desativa o catálogo Archive. Use somente itens autorizados e disponíveis publicamente. A fonte precisa ter o arquivo oficial `<identificador>_archive.torrent` e arquivos com suporte a Range. O nome do diretório raiz precisa corresponder ao identificador. O leitor HTTPS atende peças de até 8 MiB e não reconstrói arquivos de preenchimento.
- O motor aceita somente destinos HTTPS canônicos do Archive, valida o caminho a cada redirecionamento, exige IPv4 público e fixa o IP verificado na conexão TLS. Ele confere o Content-Range e o hash de cada peça, inclusive nas fronteiras entre arquivos. URLs de web seeds, peers e nós arbitrários de magnets e arquivos .torrent são descartados.
- Trackers recebidos de fontes passam por uma lista de endpoints exatos em `hyper/sources.py`. Para acrescentar trackers confiáveis use `TRACKERS` com URLs separadas por espaços. A lista do operador é uma configuração privilegiada. O Android também lê TRACKERS, CONNECTIONS, UPLOAD_KB, METADATA_TIMEOUT, START_TIMEOUT, READ_TIMEOUT e STALL_SECONDS sem modificar o arquivo existente.

### Se a busca funcionar mas o vídeo parar em Metadados

Em **Diagnósticos**, confira a porta de escuta, a tabela de nós DHT, os anúncios, os erros de tracker, os peers reportados e os conectados. Um tracker HTTP acessível pode devolver zero peers. A DHT precisa de UDP e DNS e pode demorar a formar a tabela. Uma porta local aberta não comprova acesso externo. Compare os resultados após alguns minutos em outra rede Wi-Fi autorizada. O estado do web seed e os bytes verificados ajudam a distinguir indisponibilidade da rede BitTorrent de falha HTTPS.

A preparação inteira compartilha um prazo global. Aumentá-los não cria disponibilidade. Sem peers, cache ou web seed autorizado com dados íntegros, a fonte não pode reproduzir. Tente outra publicação. A edição do Archive é priorizada na lista para evitar que dezenas de candidatos sem metadados a ocultem.

Para repetir a prova externa, rode `PYTHONPATH=. .venv/bin/python tests/archive_live.py` com as dependências de desenvolvimento e FFmpeg. O teste consulta o Archive, decodifica quadros e confere seeks. Use `FULL_MOVIE=1` para verificar também o SHA-1 dos 322.866.076 bytes da edição .ia.mp4. O digest de referência vale para essa edição específica. As provas externas dependem da rede e são separadas da suíte local.

## HyperCloud Control Center

O HyperCloud executa o HyperDebrid e o Comet na rede doméstica. Você precisa de Wi-Fi, acesso à internet para buscar fontes e peers e permissão para redistribuir os vídeos. A instalação local não exige VPS, cartão ou assinatura. O servidor inclui a edição autorizada de Big Buck Bunny no Archive. Configure os indexadores conforme a seção de busca.

### Android 13 pelo Termux

Use o Termux de 64 bits atualizado pelo F-Droid ou pelo repositório oficial. O alvo é o Galaxy A32 4G com sistema ARM64. Deixe cerca de 4 GiB livres para preparar o ambiente, além do espaço dos vídeos. Trabalhe na pasta pessoal do Termux. O armazenamento compartilhado do Android impõe restrições de execução.

```sh
pkg update
pkg install git -y
cd "$HOME"
git clone --branch v2.2.1 https://github.com/vtzindelas633-jpg/HyperDebrid.git
cd HyperDebrid
bash scripts/termux.sh
```

O instalador usa o proot-distro com suporte a imagens OCI e referências por digest. O PRoot extrai a distribuição ARM64 do Comet e usa seu Python 3.13 em um ambiente separado para o HyperDebrid. Nenhum daemon Docker ou acesso root no Android é necessário. O primeiro início baixa a distribuição, ffmpeg e pacotes Python. Se o proot-distro não reconhecer a referência, atualize os pacotes oficiais do Termux. O comando de início é sempre `bash scripts/termux.sh`.

1. Deixe a sessão aberta. Quando o endereço aparecer, abra outra sessão do Termux e execute `cd ~/HyperDebrid && cat data/ADMIN_KEY`. Guarde a chave em segredo.
2. Abra o endereço exibido no navegador e entre no Control Center. Em **Chaves de API**, escolha o perfil Smart TV. Instale o manifesto individual no Stremio.
3. Para habilitar buscas, edite `~/HyperDebrid/data/android.env` com os parâmetros de Jackett ou Prowlarr listados abaixo. Use um parâmetro por linha, sem aspas externas, preservando as aspas do JSON. Se já tiver um Comet confiável na rede, use `COMET_URLS=http://IP:PORTA` para dispensar o processo local. Pressione Ctrl+C na primeira sessão e rode o comando de início novamente.
4. O endereço vem da rota IPv4 privada. Se houver VPN, múltiplas interfaces ou troca de rede e quiser fixar o endereço, informe `AUTO_LAN=false` e `LAN_IP` no mesmo arquivo, reinicie e reinstale o manifesto caso o endereço tenha mudado. Reserve o IP no roteador. Se configurar HTTPS direto, informe `TLS_CERT=/srv/data/fullchain.pem`, `TLS_KEY=/srv/data/privkey.pem` e `PUBLIC_URL=https://nome-do-certificado:3000`. Use um certificado confiável no dispositivo e DNS que resolva para o celular.

O perfil Android usa uma vaga de download, duas respostas de vídeo simultâneas, até 48 conexões, 12 torrents e cota inicial de 6 GiB. O Comet escuta no loopback do celular na porta 18080. O supervisor tenta reiniciar processos que encerrarem enquanto a sessão estiver viva. O controle **Desligar servidor** pausa o libtorrent e bloqueia busca, reprodução e API de mídia, preservando o painel, o Comet e o manifesto. A escolha persiste. Para encerrar tudo no celular, pressione Ctrl+C. No Linux, execute `docker compose stop`.

O Android pode suspender o Termux, limitar processos filhos ou ocultar métricas de sistema. Leituras indisponíveis aparecem como **Sem leitura**. O instalador tenta manter a CPU acordada durante a sessão. Se desejar, permita uso de bateria sem restrições para o Termux nas configurações da Samsung. Vigie aquecimento, consumo e espaço disponível. Não há garantia de execução permanente ou após reinício do aparelho. Não exponha o serviço HTTP à internet.

**Alternativa se o firmware bloquear PRoot.** Use o modo Linux em um computador da rede e instale o Stremio nativo no celular. Para portar o servidor para um APK, o procedimento de engenharia é compilar libtorrent para arm64-v8a com Android NDK e JNI, hospedar a fila e o HTTP em um serviço em primeiro plano com notificação, usar armazenamento privado e Android Keystore, consultar um Comet em rede e repetir os testes de Range e suspensão em aparelho físico. Esta distribuição não inclui APK de servidor.

### Linux na rede Wi-Fi

Com Python 3, Git e Docker Compose instalados, execute `./scripts/lan.sh` na raiz do clone. O script grava o IPv4 privado detectado em BIND_IP e PUBLIC_URL no arquivo `.env` e inicia o Compose. Para escolher outra interface, use `LAN_IP=192.168.1.20 ./scripts/lan.sh` com o endereço real do computador. Leia a chave com `docker compose exec hyperdebrid cat /data/ADMIN_KEY`. Preserve o arquivo de ambiente no servidor. Para uma instalação restrita ao próprio computador, siga o modo local abaixo.

### Samsung Crystal UHD

Conecte TV e servidor à mesma rede, sem isolamento de clientes. Libere apenas a porta do serviço para a sub-rede doméstica. A URL do manifesto e a do vídeo devem apontar para o IP do servidor ou para seu domínio HTTPS. Instale pelo aplicativo do celular ou do computador e sincronize a mesma conta. Alguns clientes exigem HTTPS com certificado público e podem bloquear HTTP privado. Evite transmitir chaves sem TLS mesmo no Wi-Fi. H.264 e áudio AAC costumam ser a primeira escolha. HEVC e AV1 dependem do modelo e do player. A seleção de idioma e codec usa o nome da publicação. A altura e a largura são verificadas no vídeo antes do envio.

O painel mostra a saúde HTTP do Comet em intervalos de 20 segundos, latência, peers conectados, taxas de transferência, cota efetiva e o último resultado de busca. A saúde do Comet não confirma disponibilidade de cada indexador. O limite de downloads se adapta à memória disponível e à carga da CPU. A cota reserva espaço para o sistema e margem para oscilações de uso. A limpeza manual elimina arquivos completos sem leitores ativos. A limpeza automática segue a cota e a retenção. A versão aceita exclusivamente vídeo 1920 × 1080, inclusive para links emitidos anteriormente. Arquivos antigos de outras resoluções podem continuar no disco até a limpeza.

## Linux em modo local

Use Linux x86-64, Git, Docker Engine e o plugin Docker Compose v2 com suporte a `--wait`. Para começar, reserve 2 vCPU, 2 a 4 GiB de RAM, SSD e espaço para as imagens, os torrents inteiros e a reserva de disco. São estimativas de dimensionamento. A vazão necessária depende do bitrate de pico e do número de telas. Para um vídeo de 60 Mbit/s, por exemplo, o servidor precisa entregar mais de 7,5 MB/s continuamente, além do tráfego BitTorrent.

```sh
git clone https://github.com/vtzindelas633-jpg/HyperDebrid.git
cd HyperDebrid
cp .env.example .env
chmod 600 .env
docker compose up -d --build
docker compose ps
docker compose exec hyperdebrid cat /data/ADMIN_KEY
```

Também é possível usar `./scripts/install.sh` após o clone. O script cria o arquivo de ambiente quando necessário e aguarda os health checks. O Compose funciona sem arquivo de ambiente e inicia com os valores locais. A primeira execução gera a chave administrativa e a chave de assinatura em um volume protegido. Guarde o valor da chave administrativa em um gerenciador de segredos. Se você já definiu `ADMIN_KEY` no ambiente, use esse valor diretamente.

Acesse [o painel local](http://localhost:3000). A porta HTTP é publicada apenas no loopback. Em uma VPS sem domínio, use um túnel SSH local para administração. **A busca pelo Comet requer ao menos uma fonte autorizada configurada.** Nenhuma conta, chave ou lista de indexadores acompanha o projeto.

## Buscas automáticas

O Compose inclui uma instância interna do [Comet](https://github.com/g0ldyy/comet). O HyperDebrid consulta o recurso Stremio de torrents do Comet. O Comet resolve os metadados do IMDb, consulta os indexadores habilitados, interpreta os nomes com RTN e mantém seu próprio cache. O servidor precisa conseguir acessar os provedores de metadados e os indexadores.

1. Cadastre as fontes autorizadas no Jackett ou Prowlarr e teste a busca lá.
2. Em `.env`, configure um ou ambos os grupos abaixo. Use URLs alcançáveis pelo contêiner Comet. Os nomes de host de exemplo só funcionam se existirem na mesma rede Docker. Estes serviços não acompanham a pilha.
3. Execute `docker compose up -d --build` após alterar o ambiente. Abra uma obra no Stremio e confira **Diagnósticos** no painel.

```dotenv
SCRAPE_JACKETT=live
JACKETT_URL=http://jackett:9117
JACKETT_API_KEY=
JACKETT_INDEXERS=["indice-autorizado"]
SCRAPE_PROWLARR=live
PROWLARR_URL=http://prowlarr:9696
PROWLARR_API_KEY=
PROWLARR_INDEXERS=["1"]
```

Preencha as chaves dos serviços habilitados. Desative os demais com `false`. A lista vazia `[]` permite que o Comet descubra todos os indexadores saudáveis daquele serviço. Prefira uma lista explícita. Para usar instâncias externas confiáveis, configure `COMET_URLS` com bases separadas por vírgula, sem `/manifest.json`, credenciais HTTP, query ou fragmento. Cada base precisa retornar streams com hash ou magnet e dados suficientes para identificar o vídeo. Configure a instância para retornar torrents. URLs exclusivas de debrids externos são ignoradas.

O painel permite habilitar e desabilitar instâncias por posição, definir timeout e ajustar o cache de pesquisa. Os endereços e segredos ficam sob controle do operador no ambiente. Se reordenar as URLs, revise as seleções. O status indica o resultado da última consulta HTTP ao Comet. Um HTTP 200 com zero resultados pode refletir uma fonte fora do ar, metadados ausentes, filtros ou uma busca sem correspondências.

## HTTPS e Stremio

1. Aponte um domínio para a VPS. Libere TCP 80 e 443 para o Caddy e mantenha a porta 3000 privada. Para aceitar peers, libere TCP e UDP 6882 e permita tráfego de saída DHT. A rede deve aceitar BitTorrent.
2. Defina `PUBLIC_URL=https://seu.dominio` e `COMPOSE_PROFILES=https` em `.env`. Use uma origem, sem subdiretório ou barra final. Execute `docker compose up -d --build`. O Caddy solicitará um certificado público e encaminhará Range sem comprimir o vídeo. Verifique `curl -fsS https://seu.dominio/health`.
3. Entre no painel pelo domínio. Em **Chaves de API**, crie uma chave por pessoa ou dispositivo. Há um perfil que favorece H.264 em 1080p. Salve o segredo exibido uma vez e clique em **Abrir Stremio** ou cole a URL do manifesto na busca de add-ons do aplicativo.
4. Para reinstalar com uma chave existente, abra `/configure` na origem pública. Em TVs, instale por celular ou computador com a mesma conta e sincronize os complementos. O comportamento depende do cliente e da plataforma. `localhost` em uma TV aponta para a própria TV.

O manifesto individual tem o caminho `/addon/{chave}/manifest.json`. Trate a URL como senha, inclusive no histórico do navegador e na sincronização da conta. Revogar uma chave invalida o manifesto e novos acessos aos links gerados, inclusive novos seeks. Uma resposta HTTP já aberta pode terminar. Use HTTPS com certificado confiável para qualquer acesso remoto.

## Reprodução e classificação

- Filmes usam `tt1234567`. Episódios usam `tt1234567:1:2`. O add-on atende `/addon/{chave}/stream/{movie|series}/{id}.json`. A seleção de séries requer identificação do episódio no arquivo, como S01E02 ou 1x02. Lotes sem numeração reconhecível podem ficar indisponíveis.
- A consulta usa um pool HTTP assíncrono, concorrência limitada, até três tentativas com espera exponencial, cache por ID e deduplicação por BTIH. O add-on informa seeders apenas quando o provedor os relata. O add-on reconhece também episódios completos de um pacote parcial. A API de consulta por hash só anuncia o pacote completo.
- O ranking combina cache, peers, seeders, vazão observada ou estimada por oferta, tamanho, resolução, perfil, idioma e proporção histórica de transferências bem-sucedidas. Sem medição, a estimativa é relativa. Nenhuma taxa inventada aparece no painel.
- PT-BR, PT-PT e dual são inferidos de marcadores no nome. Uma publicação dual sem indicação brasileira permanece sem bandeira. O idioma das faixas, o HDR e os codecs informados antes da reprodução dependem da descrição da fonte.
- A primeira tentativa espera metadados e peças de inicialização. Para MP4 com índice ao final, o motor prioriza também a cauda. O ffprobe valida vídeo H.264, HEVC ou AV1 com largura real de 1920 pixels e altura superior a 720 e até 1080. Esse intervalo permite cortes cinematográficos. Vídeos sinalizados como entrelaçados, 720p e UHD são rejeitados. Contêineres MKV e MP4 são enviados sem transcodificar, preservando HDR10, HDR10+, Dolby Vision e faixas AAC, AC3 e E-AC3. O aparelho, aplicativo, tela e receptor de áudio precisam suportar o formato.
- O motor tenta até duas alternativas de mesma resolução, idioma e marcadores técnicos antes de responder. A primeira fonte selecionada fica associada ao link, inclusive em HEAD e seeks. O arquivo não muda no meio da sessão. Cada nova posição prioriza as peças e uma janela de leitura de 1 a 12 MiB conforme velocidade e variação da taxa de download. São enviados blocos de até 256 KiB após verificação das peças. Um timeout inicial resulta em 503. Uma interrupção após os cabeçalhos encerra a conexão e permite ao player retomar com Range.
- O histórico registra transferências HTTP, inclusive intervalos, e não o tempo efetivamente assistido. O gráfico soma payload BitTorrent e a taxa dos lotes HTTPS verificados. CPU e RAM refletem o sistema visível ao processo. O gráfico mantém os dois últimos minutos da sessão do navegador.

## API Store v0

Aceita `Authorization: Bearer` com chave individual ou os cabeçalhos `X-StremThru-Store-Name: hyperdebrid` e `X-StremThru-Store-Authorization: Bearer …`. O envelope de sucesso usa `data`. Erros usam `error.type`, `error.code` e `error.message`.

| Método | Caminho | Uso |
| --- | --- | --- |
| GET | `/v0/health` | Saúde, sem autenticação |
| GET | `/v0/store/user` | Conta local. O valor premium indica acesso habilitado no contrato do Comet |
| GET | `/v0/store/magnets/check?magnet=HASH1,HASH2` | Até 500 hashes. Aceita também parâmetros repetidos |
| POST | `/v0/store/magnets` | JSON com campo magnet contendo BTIH hexadecimal ou URI magnet |
| GET | `/v0/store/magnets?limit=50&offset=0` | Lista paginada da chave |
| GET | `/v0/store/magnets/{hash}` | Estado, arquivos, bytes, peers e taxas |
| POST | `/v0/store/link/generate` | JSON com campo link obtido em files. Retorna data.link temporário |
| DELETE | `/v0/store/magnets/{hash}` | Remove a associação e cancela quando não há outros usuários ou leitores |
| GET, HEAD | `/play/{id}/{assinatura}` | URL assinada. 200, 206 ou 416 para intervalos inválidos ou múltiplos |

O adaptador cobre o subconjunto **Store v0 por magnet** usado pelo cliente Python do Comet e pelo SDK StremThru. Cada chave vê sua lista, mas o cache de hashes e arquivos é compartilhado nesta instalação pessoal. O serviço não implementa upload de .torrent, Usenet nem todos os endpoints do StremThru. O Comet original restringe os nomes de serviços selecionáveis em sua interface. A integração principal usa o add-on HyperDebrid com a busca de torrents do Comet. Não é necessário aplicar patches ou registrar um debrid pago. O teste de contrato instancia diretamente a classe StremThru do Comet com o nome hyperdebrid.

## Operação e limites

| Variável | Padrão | Efeito |
| --- | --- | --- |
| PUBLIC_URL | http://localhost:3000 | Origem pública dos links |
| LOCAL_PORT, BT_PORT | 3000, 6882 | Porta HTTP local e publicação TCP/UDP de peers |
| COMET_URLS | http://comet:8000 | Instâncias confiáveis de busca |
| ADMIN_KEY, SIGNING_KEY | Geradas no volume | Sobrescritas opcionais com pelo menos 32 caracteres aleatórios |
| MAX_DOWNLOADS, MAX_STREAMS | 3, 8 | Vagas de download e respostas simultâneas de vídeo |
| MAX_JOBS, CONNECTIONS | 128, 160 | Torrents retidos e limite de conexões libtorrent |
| CACHE_GB, RESERVE_MB | 100, 1024 | Cota inicial em GiB e reserva em MiB |
| UPLOAD_KB | 1024 | Limite de upload em KiB/s. Zero libera a taxa |
| PREPARE_TIMEOUT | 30 | Teto em segundos para toda a preparação, incluindo a fila, os metadados e as alternativas |
| METADATA_TIMEOUT, START_TIMEOUT, READ_TIMEOUT | 60, 75, 60 | Espera de metadados, buffer inicial e leitura em segundos |
| STALL_SECONDS | 90 | Inatividade para recolocar downloads de fundo na fila |
| LINK_TTL | 21600 | Vida útil em segundos das URLs assinadas |
| TRACKERS | Vazio | Trackers confiáveis separados por espaços, além de DHT |

A configuração salva pelo painel prevalece sobre a cota inicial. Retenção padrão de 14 dias após o último pedido. Busca em memória por 120 segundos, respostas vazias por 10 segundos. A base do Comet possui retenção independente. A fila prioriza reprodução sobre downloads de fundo. Torrents completos podem continuar semeando. A limpeza considera a cota, a idade e os leitores ativos. O limite de 128 inclui o cache. Ao atingir o máximo, remova itens em **Downloads**.

O diretório de dados guarda as chaves, o SQLite, os metadados e os arquivos em subdiretórios por hash. Após reinicialização o libtorrent volta a verificar o conteúdo local. Isso pode atrasar a disponibilidade de arquivos grandes. Use um único processo Uvicorn por volume. Para mais usuários, dimensione rede, SSD e conexões e considere instâncias externas de Comet com PostgreSQL. O Compose prioriza uso pessoal e executa Comet com SQLite e um worker.

São aceitos torrents públicos com BTIH v1, incluindo híbridos que forneçam v1. Ao iniciar pelo add-on com índice ou episódio identificado, o motor prioriza os arquivos pedidos e mantém prioridade zero para os demais. Peças de fronteira podem incluir bytes de arquivos adjacentes. A adição manual sem seleção ainda permite baixar o pacote inteiro. O HyperStream atende até oito intervalos por requisição, incluindo multipart/byteranges. Não há suporte a torrents privados ou somente v2. O motor usa DHT IPv4, trackers aprovados e, para itens do Archive configurados, web seeds oficiais. Uma publicação exclusiva de um tracker ausente pode não iniciar. Seeders informados por indexadores podem estar desatualizados. Nenhuma disponibilidade ou velocidade mínima é garantida.

### Segurança

Use apenas instâncias Comet e fontes confiáveis em rede controlada. O serviço não resolve URLs arbitrárias fornecidas pelos usuários. O filtro de IPs do libtorrent bloqueia faixas locais, privadas, multicast e IPv6. Restrinja também o acesso de saída da VPS a redes internas e serviços de metadados de nuvem. O Comet é um serviço independente que pode seguir URLs de download dos indexadores. Não exponha sua porta de administração.

Os segredos individuais são aleatórios e armazenados como SHA-256. O painel exige a chave administrativa e a mantém na memória da aba. Links de vídeo usam HMAC-SHA256, expiração e verificação da conta no banco. A API limita o tamanho de requisições e aplica 600 requisições por minuto por endereço de conexão. Por trás do Caddy, o proxy compartilha esse limite. Não habilite logs de acesso com caminhos completos. O Compose descarta a saída do Comet porque ele pode imprimir sua senha gerada ao iniciar. Os diagnósticos locais registram eventos sem os segredos. Restrinja a leitura do arquivo de ambiente e dos backups.

### Backup e recuperação

Execute `./scripts/backup.sh` com espaço para uma cópia integral dos dados. A aplicação para durante a cópia e reinicia ao final. O script grava em `backups/<data UTC>/` a revisão Git, o ambiente quando existir e `volume.tar.gz` verificado pelo tar. O cache do Comet é reconstruído e os certificados são reemitidos se os volumes correspondentes forem perdidos. Guarde uma cópia criptografada fora do servidor. Para atualizar uma instalação em main sem alterações locais, use `./scripts/update.sh`. O script faz backup, usa avanço rápido do Git e reconstrói os serviços.

Restaure um backup confiável em um clone novo com volume vazio, sem outra pilha usando as mesmas portas. Ajuste o caminho e confira o domínio em `.env`.

```sh
export BACKUP=/caminho/absoluto/do/backup
git checkout --detach "$(cat "$BACKUP/revision")"
if test -f "$BACKUP/production.env"; then install -m 600 "$BACKUP/production.env" .env; fi
docker compose build hyperdebrid
docker compose run --rm -T --no-deps --entrypoint tar hyperdebrid -C /data -xzf - < "$BACKUP/volume.tar.gz"
docker compose up -d --wait
docker compose ps
```

Confira chaves e arquivos no painel e aguarde a reverificação. Se houver suspeita de vazamento, troque ADMIN_KEY e SIGNING_KEY, revogue as chaves individuais e reinstale o complemento. Não execute `docker compose down -v` em uma instalação que deva manter os dados.

### Diagnóstico

| Sintoma | Verificação |
| --- | --- |
| Nenhuma opção para o título | Teste o índice, os metadados e o acesso do Comet. Confira resolução e episódio |
| Processando sem progresso | Verifique peers, DHT, NAT, UDP e trackers permitidos |
| HTTP 403 | Atualize a busca para obter novo link e confira a validade da chave |
| HTTP 416 | Envie apenas um intervalo de bytes dentro do tamanho do arquivo |
| HTTP 503 | Verifique espaço, fila, compatibilidade real do arquivo e timeout de peças |
| Funciona no PC e falha na TV | Confira DNS, certificado, sincronização, codecs e perfil da chave |

## Desenvolvimento e testes

Use Python 3.12, ffmpeg com ffprobe, Node para validar o JavaScript e uv. Os testes de transferência criam vídeos próprios, um seeder e um receptor libtorrent em loopback. Os testes de integração completa usam Python 3.13 e Rust para compilar o parser do Comet.

```sh
uv venv --python 3.12
uv pip install -r requirements-dev.txt
.venv/bin/ruff check hyper tests
.venv/bin/ruff format --check hyper tests
node --check hyper/static/app.js
.venv/bin/python -m pytest -q tests/test_unit.py tests/test_engine.py
```

O procedimento abaixo inclui o teste de contrato com as revisões analisadas.

```sh
DEPS=$(mktemp -d)
git clone https://github.com/g0ldyy/comet.git "$DEPS/comet"
git -C "$DEPS/comet" checkout --detach a3b75ecbefc494747c30ab484ff86c07c61585f0
git clone https://github.com/MunifTanjim/stremthru.git "$DEPS/stremthru"
git -C "$DEPS/stremthru" checkout --detach 827fd8e43191b4f66d5feae852e12ef7470d4116
uv sync --directory "$DEPS/comet" --python 3.13 --frozen --no-dev
uv pip install --python "$DEPS/comet/.venv/bin/python" --no-deps "$DEPS/stremthru/sdk/py"
COMET_DIR="$DEPS/comet" .venv/bin/python -m pytest -q
```

Sem COMET_DIR, o teste externo é pulado. O teste cria um ID IMDb sintético e metadados locais. Duas rotas de protocolo em um servidor HTTP de teste anunciam o mesmo arquivo pelos formatos de Jackett e Prowlarr. O Comet original faz a busca e a deduplicação. O teste consome o manifesto e os streams, transfere bytes e usa o cliente de debrid original do Comet e o SDK Python do StremThru. Os testes não acessam catálogos privados e não são copiados para a imagem. A validação de dispositivos físicos, certificados de produção, indexadores de terceiros e desempenho sustentado depende da instalação.

O [workflow](.github/workflows/ci.yml) verifica lint, testes, dependências com pip-audit, Bandit e a pilha no Docker. Tags semânticas como `v2.2.1` disparam a publicação da imagem no GHCR e a criação da release após as verificações. Consulte [Actions](https://github.com/vtzindelas633-jpg/HyperDebrid/actions) para o estado de cada execução.

## Projetos e licenças

- [Comet](https://github.com/g0ldyy/comet/tree/a3b75ecbefc494747c30ab484ff86c07c61585f0) • [GPLv3](https://github.com/g0ldyy/comet/blob/a3b75ecbefc494747c30ab484ff86c07c61585f0/LICENSE). Serviço separado via HTTP, imagem oficial fixada por digest. Contratos analisados em `comet/api/endpoints/stream.py`, `comet/debrid/stremthru.py` e nos scrapers de Jackett e Prowlarr.
- [StremThru](https://github.com/MunifTanjim/stremthru/tree/827fd8e43191b4f66d5feae852e12ef7470d4116) • [MIT](https://github.com/MunifTanjim/stremthru/blob/827fd8e43191b4f66d5feae852e12ef7470d4116/LICENSE). O SDK original em `sdk/py/stremthru/client.py` é usado nos testes. A implementação do servidor Store é independente.
- [libtorrent](https://www.libtorrent.org/) • BSD. [FFmpeg](https://ffmpeg.org/legal.html) • licenças conforme o build Debian. [Caddy](https://caddyserver.com/) • Apache 2.0. Preserve os avisos e obrigações das distribuições ao redistribuir imagens.
