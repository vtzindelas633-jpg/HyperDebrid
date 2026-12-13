# Validação da v2.2.1

## Busca simultânea

Quatro pedidos pelo mesmo IMDb no add-on, dois provedores HTTP locais controlados (um imediato e um atrasado 1,6 s) e um terceiro devolvendo 503. O teste usa respostas de protocolo para medir a coordenação das consultas. A transferência de filmes está documentada separadamente.

| Medida | v2.2.0 | v2.2.1 |
|---|---:|---:|
| Conclusão das quatro buscas frias | 1,756 s | 0,224 s |
| Candidatos na primeira resposta | 2 | 1 |
| Candidatos após a resposta tardia | 2 | 2 |
| Busca quente | 4,15 ms | 6,67 ms |
| Primeira busca após reabrir o banco | 1,621 s | 7,41 ms |
| Pedidos HTTP até essa reabertura inclusive | 10 | 3 |

Teste em `tests/test_hypersearch.py`. A versão antiga foi medida com as expectativas específicas da versão nova retiradas. O custo da busca quente aumentou nesta amostra. Resultados posteriores dependem de outra consulta do Stremio.

## Conteúdo autorizado em rede externa

[Execução com os quatro filmes](https://github.com/vtzindelas633-jpg/HyperDebrid/actions/runs/49173835400). Em cada linha, a v2.2.0 rodou primeiro e a revisão a44e203 em seguida no mesmo runner Linux, com diretórios novos. Amostra única por versão. Os valores estão em segundos, salvo a coluna em ms. O tempo de reprodução começa após a consulta, inclui iniciar o FFmpeg e termina quando o programa devolve o hash do primeiro quadro. TTFB mede o primeiro corpo ASGI enviado pelo servidor. Nenhuma dessas medidas inclui a interface da TV.

| Filme | Busca fria antiga → nova | Quente nova (ms) | TTFB antigo → novo | Quadro antigo → novo |
|---|---:|---:|---:|---:|
| Big Buck Bunny | 0,809 → 0,291 | 12,4 | 1,557 → 0,716 | 1,597 → 0,769 |
| Sintel | 1,266 → 0,802 | 2,4 | 0,696 → 0,815 | 0,764 → 0,841 |
| Tears of Steel | 1,155 → 0,879 | 2,8 | 0,790 → 1,302 | 0,820 → 3,454 |
| Elephants Dream | 1,530 → 0,839 | 4,2 | 6,235 → 4,774 | 14,687 → 6,025 |

Todos passaram por avanço, retorno, intervalos e decodificação de 24 quadros. Na versão nova houve também leitura integral, SHA-1 e decodificação de Big Buck Bunny (322.866.076 bytes, 30,32 MiB/s) e Sintel (184.792.866 bytes, 3,55 MiB/s). Essas taxas incluem peças já baixadas. Sintel rodou exclusivamente via HTTPS com DHT e conexões de saída P2P desabilitadas. Os outros usaram a seleção normal, com DHT na porta 6882. A ordem, caches externos, peers e a rede influenciam essas medidas. Houve regressão no tempo até o quadro em dois casos e Elephants Dream ultrapassou cinco segundos.

## Motores no mesmo computador

Trechos autorizados de Big Buck Bunny e Sintel em 1080p. Um seeder libtorrent de loopback, mesmo arquivo e tamanho de peça, cache frio, mesmo processo de medição por execução. O teste conecta o peer explicitamente e permite loopback só na configuração do laboratório. Os metadados já estão no .torrent local e a coluna mede a espera até o motor publicar a lista de arquivos. O Silo é iniciado a frio e configurado sob demanda. Uma execução por linha, sujeita a variação de carga.

| Arquivo e transporte | Metadados (s) | TTFB (s) | Quadro (s) | MiB/s efetivos | CPU (s) | RSS (MiB) |
|---|---:|---:|---:|---:|---:|---:|
| Bunny 2.2.0 libtorrent | 0,314 | 1,911 | 3,894 | 1,05 | 0,86 | 77,8 |
| Bunny 2.2.1 libtorrent | 0,154 | 0,489 | 1,183 | 3,07 | 0,33 | 77,6 |
| Bunny 2.2.1 Silo | 0,488 | 7,689 | 8,765 | 0,47 | 2,83 | 117,4 |
| Sintel 2.2.0 libtorrent | 0,189 | 0,487 | 0,566 | 1,84 | 0,15 | 76,7 |
| Sintel 2.2.1 libtorrent | 0,157 | 0,450 | 0,702 | 1,49 | 0,22 | 76,3 |
| Sintel 2.2.1 Silo | 0,235 | 5,476 | 5,606 | 0,19 | 1,22 | 110,1 |
| Sintel repetido por 90 s, libtorrent | 0,153 | 0,573 | 0,784 | 4,78 | 1,52 | 82,1 |
| Mesmo arquivo, Silo | 0,179 | 5,758 | 6,026 | 2,89 | 5,04 | 156,8 |

Taxa efetiva = tamanho do arquivo dividido pelo tempo de inicialização, quadro e GET completo. CPU e pico RSS são amostras do processo Python (incluindo o seeder) mais o Silo, excluindo o FFmpeg. Os GETs completos foram conferidos por SHA-256. Foram exercitados HEAD, sufixo, avanço e retorno. No GET de 90 s observou-se um intervalo maior que 1 s com libtorrent (1,969 s) e nenhum com Silo (máximo 0,809 s). Intervalo entre blocos recebidos não mede congelamentos da tela. Ao encerrar o Silo à força no mesmo teste, o libtorrent recuperou o conteúdo, com primeiro quadro em 10,769 s e SHA-256 correto.

Em outra execução, o FFmpeg em ritmo natural decodificou 88 s do arquivo repetido nos dois modos. A etapa após o primeiro quadro levou 87,822 s com libtorrent e 87,718 s com Silo, sem erro de decodificação. Os picos de RSS foram 80,0 e 155,4 MiB. O teste incluiu nova leitura integral e verificação do arquivo.

### Reprodução dos testes em Linux x86-64

Use um ambiente com as dependências de desenvolvimento e FFmpeg. Forneça um MP4 autorizado com 1080p no nome. Para o teste opcional de ritmo natural use um arquivo com duração superior a 88 s.

```bash
mkdir -p data/silo
bash scripts/silo.sh install
export TEST_SILO="$PWD/data/silo/server" PYTHONPATH=.
for mode in lt silo kill; do python tests/hybrid_live.py "$VIDEO" "$mode"; done
PACED_SECONDS=88 python tests/hybrid_live.py "$VIDEO" silo
```

O instalador baixa a release oficial. Foi conferido também o SHA-256 do executável Android, ELF AArch64 com interpretador /system/bin/linker64. O teste de migração em clone descartável da v2.2.0 usou o atualizador, um banco com usuário, chaves e arquivo de cache, uma edição local de DHT e um lançador Linux de teste. Houve restauração manual e automática após falha induzida. O teste de episódios e filmes locais verificou sete seleções, incluindo MP4, MKV, duas temporadas e reabertura sem seeder.

Sem medição em Galaxy A32, PRoot físico, Samsung Crystal UHD, bateria ou oscilações reais do Wi-Fi doméstico. A verificação de troca de interface é controlada. Não há estimativa confiável de travamentos por hora. A configuração de CPU, memória e temperatura só usa sensores acessíveis. Android pode suspender o Termux.
