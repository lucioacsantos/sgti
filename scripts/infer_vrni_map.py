# Objetivo: Coleta ativos/fluxos do VMware Aria Operations for Networks (vRNI), confronta
# com o CMDB e mantém ativos, IPs, serviços e relacionamentos categorizados por tipo.
# Author: Lucio A C Santos — GitHub: https://github.com/lucioacsantos

from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Carrega variáveis de ambiente do arquivo .env
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Desabilita warnings de certificado autoassinado (appliances vRNI internos)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ==============================================================================
# VARIÁVEIS DE AMBIENTE E CONFIGURAÇÕES
# ==============================================================================
VRNI_BASE_URL = os.getenv("VRNI_BASE_URL", "").rstrip("/")
VRNI_USERNAME = os.getenv("VRNI_USERNAME", "")
VRNI_PASSWORD = os.getenv("VRNI_PASSWORD", "")
VRNI_DOMAIN_VALUE = os.getenv("VRNI_DOMAIN_VALUE", "")
VRNI_DOMAIN_TYPE = os.getenv("VRNI_DOMAIN_TYPE", "LDAP")  # LOCAL ou LDAP / VIDM

# Janela menor por padrão: execuções mais frequentes (>= 4x/dia) reduzem a carga
# por run e aproximam o CMDB do estado atual do vCenter. Primeiro sync pode usar 24.
VRNI_FLOW_HOURS = int(os.getenv("VRNI_FLOW_HOURS", "4"))

# Replay de coletas anteriores sem tocar no vRNI (testes, reprocessamento de mapeamentos)
VRNI_USE_CACHE = os.getenv("VRNI_USE_CACHE", "false").lower() == "true"
VRNI_CACHE_DIR = os.getenv("VRNI_CACHE_DIR", ".")

CMDB_BASE_URL = os.getenv("CMDB_BASE_URL", "").rstrip("/")
CMDB_SERVICE_TOKEN = os.getenv("CMDB_SERVICE_TOKEN", "")

DRY_RUN = os.getenv("DRY_RUN", "false").lower() == "true"

# Tipos de relacionamento usados na categorização de fluxos (criados se faltarem)
TIPOS_RELACIONAMENTO = {
    "HOSPEDADO_EM": "Ativo virtual hospedado em hypervisor/host físico",
    "CONSOME": "Dependência de rede/serviço de negócio identificada via fluxo",
    "ACESSA_BANCO": "Conexão de aplicação a banco de dados (porte de SGBD)",
    "RESOLVE_DNS": "Consultas/resoluções de DNS",
    "AUTENTICA_VIA": "Autenticação e diretórios (Kerberos/LDAP/AD)",
    "BACKUP_VIA": "Tráfego de backup e storage (Veeam/NFS/iSCSI)",
    "GERENCIADO_POR": "Administração e monitoramento (SSH/WinRM/Zabbix)",
    "REPLICA_DE": "Replicação/configuração DR (SRM, standby de banco)",
}

# Aliases de tipo de ativo por ordem de preferência (nomes já cadastrados no CMDB)
ALIASES_TIPO_ATIVO = {
    "SERVIDOR VIRTUAL": ["SERVIDOR VIRTUAL", "VM", "VIRTUAL MACHINE", "MAQUINA VIRTUAL"],
    "SERVIDOR FÍSICO": ["SERVIDOR FÍSICO", "SERVIDOR FISICO", "BM", "HYPERVISOR", "HOST FÍSICO", "HOST FISICO"],
}

# Sufixos heurísticos de par SRM (origem "app-01" <-> réplica "app-01-dr")
REPLICA_NAME_SUFFIXES = ["-dr", "-rp", "-rep"]

# Mapeamento de portas conhecidas -> nome do serviço (usado em /servicos/ e nas descrições)
KNOWN_SERVICES = {
    22: "SSH Management",
    53: "DNS",
    80: "HTTP",
    88: "Kerberos / AD Auth",
    389: "LDAP / Active Directory",
    443: "HTTPS",
    445: "SMB / File Server",
    464: "Kerberos Password",
    515: "LPD / Print Service",
    1433: "SQL Server Database",
    1521: "Oracle Database Listener",
    2484: "Oracle Database TCPS",
    27017: "MongoDB Database",
    3260: "iSCSI Target",
    3268: "Global Catalog AD",
    3306: "MySQL Database",
    5432: "PostgreSQL Database",
    5984: "CouchDB Database",
    5985: "WinRM Management",
    5986: "WinRM HTTPS Management",
    6081: "OpenShift Geneve Overlay",
    9200: "Elasticsearch API",
    10050: "Zabbix Agent",
    10051: "Zabbix Trapper",
    10250: "Kubernetes Kubelet API",
    11211: "Memcached Database",
    2049: "NFS Storage",
    33221: "Veeam Backup Transport",
}

# Categorização de portas -> tipo de relacionamento (mantém o CONSOME "limpo":
# só dependência de negócio; DNS/AD/backup/gestão/banco ganham tipo próprio)
PORT_CATEGORY: Dict[str, Set[int]] = {
    "ACESSA_BANCO": {1521, 2484, 1433, 3306, 5432, 27017, 6379, 9200, 5984, 11211, 7687},
    "RESOLVE_DNS": {53},
    "AUTENTICA_VIA": {88, 389, 464, 636, 3268},
    "BACKUP_VIA": {33221, 2049, 3260},
    "GERENCIADO_POR": {22, 5985, 5986, 10050, 10051},
}
PORT_TO_CATEGORY: Dict[int, str] = {
    port: categoria
    for categoria, ports in PORT_CATEGORY.items()
    for port in ports
}

# Sub-redes de estações de trabalho, VPN de usuários e link-local a ignorar na descoberta física
IGNORED_CIDRS = [
    ipaddress.ip_network("10.253.0.0/16"),  # Estações de trabalho / VPN
    ipaddress.ip_network("10.121.0.0/16"),  # Rede VDI (GEGPP, GEDAX, etc.)
    ipaddress.ip_network("169.254.0.0/16"),  # Link-local
    ipaddress.ip_network("127.0.0.0/8"),  # Loopback
]

# Portas típicas de estações cliente (não caracterizam o IP de origem como servidor)
CLIENT_ONLY_PORTS = {
    53,
    88,
    123,
    135,
    137,
    138,
    139,
    389,
    445,
    464,
    636,
    3268,
}


def is_ignored_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast:
            return True
        return any(ip_obj in net for net in IGNORED_CIDRS)
    except ValueError:
        return True


def normalize_port(port: int, iana_name: str) -> Tuple[str, str]:
    """Retorna (porta_str, nome_servico). Portas dinâmicas >= 49152 não caracterizam serviço."""
    if port >= 49152:
        return "Dynamic-High-Ports", "RPC/Dynamic-High-Ports"
    svc_name = (
        KNOWN_SERVICES.get(port)
        or (iana_name.upper() if iana_name else None)
        or f"PORT-{port}"
    )
    return str(port), svc_name


def categoria_da_porta(port: int) -> str:
    return PORT_TO_CATEGORY.get(port, "CONSOME")


def _ip_e_primario_por_rede(ip_str: str, gateway: str) -> bool:
    """Compara via sub-rede /24 em vez de startswith (evita 10.1.1 casar 10.1.101.x)."""
    if not gateway:
        return False
    try:
        rede = ipaddress.ip_network(f"{gateway}/24", strict=False)
        return ipaddress.ip_address(ip_str) in rede
    except ValueError:
        return False


# ==============================================================================
# 1. CLIENTE API: VMWARE ARIA OPERATIONS FOR NETWORKS (vRNI)
# ==============================================================================
class AriaNetworksClient:

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        domain_type: str,
        domain_value: Optional[str] = None,
    ):
        self.base_url = base_url
        self.credenciais = (username, password, domain_type, domain_value)
        self.session = requests.Session()
        self.session.verify = False
        self.session.headers.update({"Content-Type": "application/json"})
        self._authenticate(*self.credenciais)

    def _authenticate(
        self,
        username: str,
        password: str,
        domain_type: str,
        domain_value: Optional[str] = None,
    ):
        domain_obj: Dict[str, str] = {"domain_type": domain_type}
        if domain_type.upper() != "LOCAL" and domain_value:
            domain_obj["value"] = domain_value

        payload = {
            "username": username,
            "password": password,
            "domain": domain_obj,
        }
        resp = self.session.post(
            f"{self.base_url}/api/ni/auth/token", json=payload, timeout=30
        )
        resp.raise_for_status()
        token = resp.json()["token"]
        self.session.headers.update({"Authorization": f"NetworkInsight {token}"})

    def _request_com_reauth(self, method: str, url: str, **kwargs) -> requests.Response:
        """Re-autentica automaticamente em 401 (token vRNI expira em runs longas)."""
        for tentativa in range(2):
            resp = self.session.request(method, url, **kwargs)
            if resp.status_code == 401 and tentativa == 0:
                print("[vRNI AVISO] Token expirado — re-autenticando...")
                self._authenticate(*self.credenciais)
                continue
            return resp
        return resp

    def _search_ql(self, query: str, time_range: Optional[dict] = None) -> List[str]:
        """Executa consulta via /api/ni/search/ql paginando via cursor ou start_index."""
        entity_ids: List[str] = []
        seen_ids: Set[str] = set()
        start_index = 0
        page_size = 500
        cursor: Optional[str] = None

        while True:
            payload: Dict[str, Any] = {"query": query, "size": page_size}
            if time_range:
                payload["time_range"] = time_range
            if cursor:
                payload["cursor"] = cursor
            else:
                payload["start_index"] = start_index

            resp = self._request_com_reauth(
                "POST", f"{self.base_url}/api/ni/search/ql", json=payload, timeout=60
            )
            resp.raise_for_status()
            data = resp.json()

            total_hits = data.get("search_response_total_hits", 0)
            raw_resp = data.get("entity_list_response") or []

            if isinstance(raw_resp, dict):
                items = raw_resp.get("results") or raw_resp.get("entity_list") or []
                next_cursor = raw_resp.get("cursor") or data.get("cursor")
            else:
                items = raw_resp
                next_cursor = data.get("cursor")

            if start_index == 0 and not cursor:
                print(f"[vRNI] Query '{query}' -> Total encontrado no vRNI: {total_hits}")

            added_in_page = 0
            for item in items:
                eid = (
                    item
                    if isinstance(item, str)
                    else (item.get("entity_id") or item.get("entity", {}).get("entity_id"))
                )
                if eid and eid not in seen_ids:
                    seen_ids.add(eid)
                    entity_ids.append(eid)
                    added_in_page += 1

            if not items or added_in_page == 0 or len(entity_ids) >= total_hits:
                break

            if next_cursor:
                cursor = next_cursor
            else:
                start_index += len(items)

        return entity_ids

    def _fetch_entities_details(self, entity_type: str, entity_ids: List[str]) -> List[dict]:
        """Busca o objeto completo de cada entidade via /api/ni/entities/fetch-v2 (com fallback paralelo)."""
        if not entity_ids:
            print(f"[vRNI AVISO] Lista de IDs vazia para {entity_type}.")
            return []

        details: List[dict] = []
        batch_size = 100

        for i in range(0, len(entity_ids), batch_size):
            batch = entity_ids[i : i + batch_size]

            resp = self._request_com_reauth(
                "POST", f"{self.base_url}/api/ni/entities/fetch-v2",
                json={"entity_ids": batch}, timeout=60,
            )

            if resp.status_code in (400, 404):
                now_ts = int(datetime.now(timezone.utc).timestamp())
                alt_payload = {
                    "entities": [
                        {"entity_id": eid, "entity_type": entity_type, "time": now_ts}
                        for eid in batch
                    ]
                }
                resp = self._request_com_reauth(
                    "POST", f"{self.base_url}/api/ni/entities/fetch",
                    json=alt_payload, timeout=60,
                )

            if resp.status_code in (400, 404):
                endpoint_map = {"VirtualMachine": "vms", "Flow": "flows"}
                subpath = endpoint_map.get(entity_type)
                if subpath:

                    def _fetch_one(eid: str) -> Optional[dict]:
                        r = self._request_com_reauth(
                            "GET", f"{self.base_url}/api/ni/entities/{subpath}/{eid}",
                            timeout=30,
                        )
                        return r.json() if r.ok else None

                    with ThreadPoolExecutor(max_workers=10) as pool:
                        for res in pool.map(_fetch_one, batch):
                            if res:
                                details.append(res)
                    continue

            resp.raise_for_status()
            data = resp.json()

            items = data.get("results") or (data if isinstance(data, list) else [])
            for item in items:
                if isinstance(item, dict):
                    details.append(item.get("entity", item))

        return details

    def collect_vms(self) -> List[dict]:
        print("[vRNI] Coletando inventário de Virtual Machines...")
        ids = self._search_ql("vms")
        vms = self._fetch_entities_details("VirtualMachine", ids)
        print(f"[vRNI] Total de VMs coletadas: {len(vms)}")
        return vms

    def collect_internal_flows(self, hours: int = 24) -> List[dict]:
        print(f"[vRNI] Coletando fluxos internos (EAST_WEST + ALLOW) das últimas {hours}h...")
        now = datetime.now(timezone.utc)
        start = now - timedelta(hours=hours)
        time_range = {
            "start_time": int(start.timestamp()),
            "end_time": int(now.timestamp()),
        }
        query = (
            "flows where flow_tag = 'TAG_EAST_WEST_TRAFFIC' and firewall_action ="
            " 'ALLOW'"
        )
        ids = self._search_ql(query, time_range=time_range)
        flows = self._fetch_entities_details("Flow", ids)
        print(f"[vRNI] Total de fluxos internos coletados: {len(flows)}")
        return flows


def carregar_ou_coletar(vrni: Optional[AriaNetworksClient], hours: int) -> Tuple[List[dict], List[dict]]:
    """Coleta no vRNI (e grava cache) ou repõe coleta anterior do cache (VRNI_USE_CACHE).

    O cache permite reprocessar mapeamentos/confronto sem nova coleta — útil em
    execuções frequentes e para testar integrações contra CMDBs de teste."""
    caminho_vms = os.path.join(VRNI_CACHE_DIR, "vms.json")
    caminho_flows = os.path.join(VRNI_CACHE_DIR, "flows.json")

    if VRNI_USE_CACHE:
        with open(caminho_vms, encoding="utf-8") as f:
            vms = json.load(f)
        with open(caminho_flows, encoding="utf-8") as f:
            flows = json.load(f)
        idade_h = (
            (datetime.now(timezone.utc) - datetime.fromtimestamp(os.path.getmtime(caminho_flows), timezone.utc)).total_seconds() / 3600
        )
        print(f"[CACHE] Reprocessando coleta em cache ({len(vms)} VMs, {len(flows)} fluxos, idade {idade_h:.1f}h)")
        return vms, flows

    if vrni is None:
        raise RuntimeError("vRNI não configurado e VRNI_USE_CACHE=false")
    vms = vrni.collect_vms()
    flows = vrni.collect_internal_flows(hours=hours)
    with open(caminho_vms, "w", encoding="utf-8") as f:
        json.dump(vms, f, indent=2, ensure_ascii=False)
    with open(caminho_flows, "w", encoding="utf-8") as f:
        json.dump(flows, f, indent=2, ensure_ascii=False)
    print("[EXPORT] Arquivos vms.json e flows.json gerados com sucesso.")
    return vms, flows


# ==============================================================================
# 2. CLIENTE API: LUMEN / SGTI CMDB (CONFRONTO E SINCRONIZAÇÃO)
# ==============================================================================
class LumenCmdbClient:

    def __init__(self, base_url: str, service_token: str, dry_run: bool = False):
        self.base_url = base_url
        self.dry_run = dry_run
        self.session = requests.Session()

        retry = Retry(total=3, backoff_factor=0.5, status_forcelist=[429, 500, 502, 503, 504])
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))

        self.session.headers.update({
            "Content-Type": "application/json",
            "X-Service-Token": service_token,
        })

        # Tabelas auxiliares
        self.tipos_ativo: Dict[str, int] = {}
        self.ambientes: Dict[str, int] = {}
        self.status_ativo: Dict[str, int] = {}
        self.sos: Dict[str, int] = {}
        self.tipos_rel: Dict[str, int] = {}

        # Índices de confronto com fontes existentes no CMDB
        self.ativos_by_name: Dict[str, dict] = {}
        self.ativos_by_id: Dict[int, dict] = {}
        self.ip_records: Dict[str, dict] = {}          # ip -> registro completo (id, ativo_id, ativo)
        self.ips_por_ativo: Dict[int, Dict[str, dict]] = defaultdict(dict)
        self.rels_index: Dict[Tuple[int, int, int], dict] = {}  # (origem, destino, tipo) -> rel
        self.rels_por_ativo: Dict[int, List[dict]] = defaultdict(list)  # ativo id -> rels envolvendo
        self.existing_services: Set[Tuple[int, str]] = set()

    def _parse_json_response(self, resp: requests.Response) -> Any:
        resp.raise_for_status()
        if not resp.text or not resp.text.strip():
            return None
        try:
            return resp.json()
        except requests.exceptions.JSONDecodeError as exc:
            ctype = resp.headers.get("Content-Type", "desconhecido")
            preview = resp.text.strip()[:200]
            raise RuntimeError(
                f"Resposta não-JSON (HTTP {resp.status_code}, Content-Type: {ctype})"
                f" em {resp.url}: {preview}"
            ) from exc

    def _fake_response(self, path: str, payload: dict) -> dict:
        print(f"[DRY-RUN POST {path}] {json.dumps(payload, ensure_ascii=False)}")
        return {**payload, "id": -1}

    def _get(self, path: str, params: Optional[dict] = None) -> Any:
        resp = self.session.get(f"{self.base_url}{path}", params=params, timeout=30)
        return self._parse_json_response(resp)

    def _post(self, path: str, payload: dict) -> Any:
        if self.dry_run:
            return self._fake_response(path, payload)
        resp = self.session.post(f"{self.base_url}{path}", json=payload, timeout=30)
        return self._parse_json_response(resp)

    def _put(self, path: str, payload: dict) -> Optional[dict]:
        if self.dry_run:
            print(f"[DRY-RUN PUT {path}] {json.dumps(payload, ensure_ascii=False)}")
            return {**payload, "id": -1}
        resp = self.session.put(f"{self.base_url}{path}", json=payload, timeout=30)
        return self._parse_json_response(resp)

    def _delete(self, path: str) -> None:
        if self.dry_run:
            print(f"[DRY-RUN DELETE {path}]")
            return
        resp = self.session.delete(f"{self.base_url}{path}", timeout=30)
        if resp.status_code not in (200, 204, 404):
            resp.raise_for_status()

    def load_existing_state(self):
        """Carrega todo o inventário atual do CMDB (de todas as fontes) para confronto."""
        print("[CMDB] Carregando estado atual e tabelas auxiliares...")
        self.tipos_ativo = {
            x["nome"].upper(): x["id"] for x in self._get("/tipos-ativos/")
        }
        self.ambientes = {
            x["nome"].upper(): x["id"] for x in self._get("/ambientes/")
        }
        self.status_ativo = {
            x["nome"].upper(): x["id"] for x in self._get("/status-ativos/")
        }
        self.sos = {
            x["descricao"].upper(): x["id"]
            for x in self._get("/sistema-operacional/")
        }

        # 1. Paginar todos os Ativos já cadastrados no CMDB
        skip = 0
        while True:
            batch = self._get("/ativos/", params={"skip": skip, "limit": 200})
            if not batch:
                break
            for ativo in batch:
                nome_norm = ativo["nome"].strip().lower()
                self.ativos_by_name[nome_norm] = ativo
                self.ativos_by_id[ativo["id"]] = ativo
            skip += len(batch)

        # 2. Paginar todos os Endereços IP já cadastrados no CMDB (limite server-side: 100)
        skip = 0
        while True:
            batch = self._get("/enderecos-ip/", params={"skip": skip, "limit": 100})
            if not batch:
                break
            for ip_rec in batch:
                self.ip_records[ip_rec["ip"].strip()] = ip_rec
                self.ips_por_ativo[ip_rec["ativo_id"]][ip_rec["ip"].strip()] = ip_rec
            skip += len(batch)

        # 3. Paginar todos os Relacionamentos existentes (com id para manutenção)
        skip = 0
        while True:
            batch = self._get("/relacionamentos/", params={"skip": skip, "limit": 200})
            if not batch:
                break
            for r in batch:
                self._indexar_rel(r)
            skip += len(batch)

        # 4. Carregar Serviços existentes (considerando tanto ativo_id quanto host_id)
        for s in self._get("/servicos/"):
            target_id = s.get("ativo_id") or s.get("host_id")
            if target_id and s.get("nome"):
                self.existing_services.add((target_id, s["nome"].strip().upper()))

        print(
            f"[CMDB] Estado carregado: {len(self.ativos_by_name)} ativos, "
            f"{len(self.ip_records)} IPs, {len(self.rels_index)} relacionamentos, "
            f"{len(self.existing_services)} serviços."
        )

    def _indexar_rel(self, rel: dict) -> None:
        self.rels_index[(rel["origem_id"], rel["destino_id"], rel["tipo_id"])] = rel
        self.rels_por_ativo[rel["origem_id"]].append(rel)
        if rel["destino_id"] != rel["origem_id"]:
            self.rels_por_ativo[rel["destino_id"]].append(rel)

    def _desindexar_rel(self, rel: dict) -> None:
        self.rels_index.pop((rel["origem_id"], rel["destino_id"], rel["tipo_id"]), None)
        for lista in (self.rels_por_ativo.get(rel["origem_id"]), self.rels_por_ativo.get(rel["destino_id"])):
            if lista and rel in lista:
                lista.remove(rel)

    def bootstrap_tipos_relacionamento(self) -> None:
        """Garante todos os tipos de relacionamento da categorização (idempotente)."""
        existentes = {x["nome"].upper(): x["id"] for x in self._get("/tipos-relacionamento/")}
        self.tipos_rel = existentes
        for rel_name, rel_desc in TIPOS_RELACIONAMENTO.items():
            if rel_name in self.tipos_rel:
                continue
            created = self._post(
                "/tipos-relacionamento/",
                {"nome": rel_name, "descricao": rel_desc},
            )
            self.tipos_rel[rel_name] = created["id"]
            print(f"[CMDB] Tipo de relacionamento criado: {rel_name} (id={created['id']})")

    def resolve_tipos_ativo(self) -> Tuple[int, int]:
        """Resolve tipo de VM e de host físico com aliases; aborta sem tipo válido
        (fallback silencioso para id 1 gravava dados errados)."""
        def _resolve(alvo: str) -> int:
            for alias in ALIASES_TIPO_ATIVO[alvo]:
                if alias in self.tipos_ativo:
                    return self.tipos_ativo[alias]
            raise RuntimeError(
                f"Nenhum '{alvo}' encontrado em /tipos-ativos/ "
                f"(aliases: {', '.join(ALIASES_TIPO_ATIVO[alvo])}; nomes presentes:"
                f" {', '.join(self.tipos_ativo.keys())}). Cadastre o tipo antes de rodar."
            )

        return _resolve("SERVIDOR VIRTUAL"), _resolve("SERVIDOR FÍSICO")

    def get_or_create_so(self, os_full_name: str) -> Optional[int]:
        if not os_full_name:
            return None
        key = os_full_name.upper()
        if key in self.sos:
            return self.sos[key]
        abbr = re.sub(r"\(.*?\)", "", os_full_name).strip()[:30]
        created = self._post(
            "/sistema-operacional/",
            {"abreviacao": abbr, "descricao": os_full_name},
        )
        self.sos[key] = created["id"]
        return created["id"]

    def infer_ambiente_id(self, vm_name: str, segments: List[str]) -> Optional[int]:
        context = f"{vm_name} {' '.join(segments)}".upper()
        if any(
            tag in context
            for tag in ["PROD", "PRD", "10.31", "10.32", "10.35", "10.37", "10.63"]
        ):
            return self.ambientes.get("PRODUÇÃO") or self.ambientes.get("PRODUCAO")
        if any(tag in context for tag in ["HOM", "HML", "10.9"]):
            return self.ambientes.get("HOMOLOGAÇÃO") or self.ambientes.get(
                "HOMOLOGACAO"
            )
        if any(tag in context for tag in ["LAB", "DEV"]):
            return self.ambientes.get("DESENVOLVIMENTO") or self.ambientes.get("LAB")
        return None

    def resolve_ativo(self, vm_name: Optional[str], ip: str) -> Optional[int]:
        """Resolve o ativo por nome (vRNI), com fallback pelo IP já mapeado no CMDB."""
        if vm_name:
            ativo = self.ativos_by_name.get(vm_name.strip().lower())
            if ativo:
                return ativo["id"]
        return self.ip_records.get(ip.strip(), {}).get("ativo_id") or None

    def reconcile_and_upsert_ativo(self, nome: str, proposed: dict) -> Tuple[int, str]:
        """
        Confronta o ativo coletado no vRNI com o registro existente no CMDB.
        Preserva campos preenchidos por outras fontes (ex.: areas_id, criticidade_id)
        e executa PUT apenas se for novo ou se houver alteração nos metadados de infra.
        """
        nome_norm = nome.strip().lower()
        existing = self.ativos_by_name.get(nome_norm)

        if not existing:
            res = self._put(f"/ativos/{nome}", proposed)
            self.ativos_by_name[nome_norm] = res
            self.ativos_by_id[res["id"]] = res
            return res["id"], "CREATED"

        merged = {
            "nome": existing["nome"],
            "descricao": proposed.get("descricao") or existing.get("descricao"),
            "tipo_id": proposed.get("tipo_id") or existing.get("tipo_id"),
            "ambiente_id": existing.get("ambiente_id") or proposed.get("ambiente_id"),
            "status_id": proposed.get("status_id") or existing.get("status_id"),
            "sor_id": proposed.get("sor_id") or existing.get("sor_id"),
            "areas_id": existing.get("areas_id"),
            "criticidade_id": existing.get("criticidade_id"),
        }

        has_diff = any(
            merged.get(k) != existing.get(k)
            for k in ["descricao", "tipo_id", "ambiente_id", "status_id", "sor_id"]
        )

        if has_diff:
            res = self._put(f"/ativos/{existing['nome']}", merged)
            self.ativos_by_name[nome_norm] = res
            return existing["id"], "UPDATED"

        return existing["id"], "UNCHANGED"

    def upsert_relacionamento(
        self, origem_id: int, destino_id: int, tipo_id: int, descricao: str
    ) -> str:
        """Cria ou atualiza o relacionamento do triplo (origem, destino, tipo).

        O servidor deduplica pelo triplo e SOBRESCREVE a descricao — para não
        perder informação de múltiplas portas, a descrição agregada é comparada
        antes de qualquer PUT (reexecuções são no-ops)."""
        existente = self.rels_index.get((origem_id, destino_id, tipo_id))
        if existente and (existente.get("descricao") or "") == (descricao or ""):
            return "UNCHANGED"
        payload = {
            "origem_id": origem_id,
            "destino_id": destino_id,
            "tipo_id": tipo_id,
            "descricao": descricao,
        }
        if existente:
            res = self._put(f"/relacionamentos/{existente['id']}", payload)
            if res and isinstance(res, dict):
                self._desindexar_rel(existente)
                nova = {**existente, "descricao": descricao}
                self._indexar_rel(nova)
            return "UPDATED"

        res = self._post("/relacionamentos/", payload)
        if res and isinstance(res, dict) and res.get("id", -1) > 0:
            rel = {**payload, "id": res["id"]}
            self._indexar_rel(rel)
        return "CREATED"

    def manter_hospedagem(self, vm_id: int, host_id: int, tipo_id: int, descricao: str) -> Tuple[str, int]:
        """Sincroniza a hospedagem da VM no host atual do vCenter.

        Se a VM migrou, relacionamentos HOSPEDADO_EM para hosts antigos são
        removidos; relações invertidas (host->VM) são normalizadas. Retorna
        (ação, rel_id)."""
        acao = "UNCHANGED"
        removidos = 0

        atual = self.rels_index.get((vm_id, host_id, tipo_id))
        if atual is None and (host_id, vm_id, tipo_id) in self.rels_index:
            # Relação invertida: recria na direção canônica VM->host
            r_invertida = self.rels_index[(host_id, vm_id, tipo_id)]
            self._delete(f"/relacionamentos/{r_invertida['id']}")
            self._desindexar_rel(r_invertida)
            removidos += 1
            atual = None
            if not self.dry_run:
                acao = "REINVERTIDA"

        if atual is None:
            res = self._post(
                "/relacionamentos/",
                {"origem_id": vm_id, "destino_id": host_id, "tipo_id": tipo_id, "descricao": descricao},
            )
            if res and isinstance(res, dict) and res.get("id", -1) > 0:
                self._indexar_rel({**{
                    "origem_id": vm_id, "destino_id": host_id, "tipo_id": tipo_id,
                    "descricao": descricao, "id": res["id"],
                }})
            acao = "CREATED"
            return acao, res["id"] if isinstance(res, dict) else -1

        if (atual.get("descricao") or "") != descricao:
            res = self._put(
                f"/relacionamentos/{atual['id']}",
                {
                    "origem_id": atual["origem_id"],
                    "destino_id": atual["destino_id"],
                    "tipo_id": tipo_id,
                    "descricao": descricao,
                },
            )
            if res and isinstance(res, dict):
                self._desindexar_rel(atual)
                self._indexar_rel({**atual, "descricao": descricao, "origem_id": atual["origem_id"]})
            acao = "UPDATED"

        # VM migrou: remove vínculos restantes para hosts antigos (qualquer direção)
        for rel in list(self.rels_por_ativo.get(vm_id, [])):
            if rel["tipo_id"] != tipo_id:
                continue
            if rel["origem_id"] == vm_id and rel["destino_id"] == host_id:
                continue
            if rel["origem_id"] == vm_id or rel["destino_id"] == vm_id:
                self._delete(f"/relacionamentos/{rel['id']}")
                self._desindexar_rel(rel)
                removidos += 1
                if acao == "UNCHANGED":
                    acao = "HOST_MIGRADO"

        return acao, atual["id"] if atual else -1

    def sincronizar_ips(self, vm_id: int, ips_vistos: Set[str], gateway: str) -> Dict[str, int]:
        """Sincroniza IPs do ativo com a coleta atual do vRNI:
        - registra IPs novos;
        - transfere IP que o CMDB ainda aponta para outro ativo (VM reIP/movida),
          desativando o registro antigo;
        - desativa IPs do CMDB deste ativo que a coleta atual não lista mais.
        POST /enderecos-ip/ é upsert do par (ativo_id, ip)."""
        resultados = {"CREATED": 0, "TRANSFERIDO": 0, "REATIVADO": 0, "DESATIVADO": 0, "ERRO": 0}
        gw_prefix = ".".join(gateway.split(".")[:3]) if gateway else ""

        for ip_addr in sorted(ips_vistos):
            rec = self.ip_records.get(ip_addr)
            is_primary = _ip_e_primario_por_rede(ip_addr, gateway) or bool(
                gw_prefix and ip_addr.startswith(gw_prefix)
            )
            try:
                if rec is None:
                    self._post("/enderecos-ip/", {
                        "ativo_id": vm_id, "ip": ip_addr,
                        "tipo": "IPv6" if ":" in ip_addr else "IPv4",
                        "primario": is_primary, "ativo": True,
                    })
                    novo = {"id": -1, "ativo_id": vm_id, "ip": ip_addr, "ativo": True,
                            "primario": is_primary, "tipo": "IPv6" if ":" in ip_addr else "IPv4"}
                    self.ip_records[ip_addr] = novo
                    self.ips_por_ativo[vm_id][ip_addr] = novo
                    resultados["CREATED"] += 1
                elif rec["ativo_id"] != vm_id and rec.get("ativo", True):
                    # IP registrado para outro ativo: desativa o antigo, registra o novo
                    self._post("/enderecos-ip/", {
                        "ativo_id": rec["ativo_id"], "ip": ip_addr, "ativo": False,
                        "tipo": rec.get("tipo") or "IPv4", "primario": False,
                    })
                    self._post("/enderecos-ip/", {
                        "ativo_id": vm_id, "ip": ip_addr,
                        "tipo": "IPv6" if ":" in ip_addr else "IPv4",
                        "primario": is_primary, "ativo": True,
                    })
                    resultados["TRANSFERIDO"] += 1
                elif not rec.get("ativo", True):
                    self._post("/enderecos-ip/", {
                        "ativo_id": vm_id, "ip": ip_addr,
                        "tipo": "IPv6" if ":" in ip_addr else "IPv4",
                        "primario": is_primary, "ativo": True,
                    })
                    resultados["REATIVADO"] += 1
                else:
                    # Já é do ativo e ativo; garante primário/ativo consistentes
                    if is_primary and not rec.get("primario", False):
                        self._post("/enderecos-ip/", {
                            "ativo_id": vm_id, "ip": ip_addr,
                            "tipo": "IPv6" if ":" in ip_addr else "IPv4",
                            "primario": True, "ativo": True,
                        })
            except requests.exceptions.HTTPError as err:
                resultados["ERRO"] += 1
                detail = err.response.text[:200] if err.response is not None else ""
                print(
                    f"[AVISO /enderecos-ip/] Falha no IP {ip_addr} do ativo_id={vm_id}: "
                    f"HTTP {err.response.status_code} - {detail}"
                )

        # IPs do CMDB neste ativo que a coleta atual não enxerga mais -> desativa
        for ip_addr, rec in list(self.ips_por_ativo.get(vm_id, {}).items()):
            if ip_addr in ips_vistos or not rec.get("ativo", True):
                continue
            try:
                self._post("/enderecos-ip/", {
                    "ativo_id": vm_id, "ip": ip_addr,
                    "tipo": rec.get("tipo") or ("IPv6" if ":" in ip_addr else "IPv4"),
                    "primario": False, "ativo": False,
                })
                rec["ativo"] = False
                resultados["DESATIVADO"] += 1
            except requests.exceptions.HTTPError as err:
                resultados["ERRO"] += 1
                detail = err.response.text[:200] if err.response is not None else ""
                print(
                    f"[AVISO /enderecos-ip/] Falha ao desativar IP {ip_addr} do ativo_id={vm_id}: "
                    f"HTTP {err.response.status_code} - {detail}"
                )

        return resultados


# ==============================================================================
# 3. ORQUESTRAÇÃO: COLETA -> CONFRONTO -> CARGA CMDB
# ==============================================================================
def main():
    # Etapa A: Coleta no Aria Operations (vRNI) — ou replay do cache
    vrni = None
    if not VRNI_USE_CACHE:
        vrni = AriaNetworksClient(
            VRNI_BASE_URL, VRNI_USERNAME, VRNI_PASSWORD, VRNI_DOMAIN_TYPE,
            VRNI_DOMAIN_VALUE,
        )
    vms_data, flows_data = carregar_ou_coletar(vrni, hours=VRNI_FLOW_HOURS)

    # Etapa B: Confronto com o CMDB existente
    cmdb = LumenCmdbClient(CMDB_BASE_URL, CMDB_SERVICE_TOKEN, dry_run=DRY_RUN)
    cmdb.load_existing_state()
    cmdb.bootstrap_tipos_relacionamento()

    tipo_vm_id, tipo_host_id = cmdb.resolve_tipos_ativo()
    status_ativo_id = cmdb.status_ativo.get("ATIVO")

    stats = {"CREATED": 0, "UPDATED": 0, "UNCHANGED": 0}
    hosp_stats: Dict[str, int] = defaultdict(int)
    rel_por_categoria: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    ip_stats: Dict[str, int] = defaultdict(int)

    existing_clusters = {c["nome"] for c in cmdb._get("/clusters/")}
    processed_hosts: Dict[str, int] = {}
    vm_processadas: Set[str] = set()

    # Processamento de VMs e Hosts ESXi (dup nas réplicas SRM: mesmo nome em DC de DR)
    for vm in vms_data:
        vm_name = vm["name"]
        if vm_name.strip().lower() in vm_processadas:
            print(f"[AVISO] VM '{vm_name}' aparece em mais de um DC — hospedagem/IP processados apenas na 1ª ocorrência.")
            continue
        vm_processadas.add(vm_name.strip().lower())
        host_name = vm["host"]["entity_name"]
        cluster_name = vm["cluster"]["entity_name"]
        dc_name = vm["datacenter"]["entity_name"]
        segments = [net["entity_name"] for net in vm.get("layer2_networks", [])]
        dr_protected = "SRM-com.vmware.vcDr:::protected" in vm.get("tag_keys", [])

        if cluster_name not in existing_clusters:
            cmdb._post(
                "/clusters/",
                {"nome": cluster_name, "descricao": f"Datacenter: {dc_name}"},
            )
            existing_clusters.add(cluster_name)

        if host_name not in processed_hosts:
            h_id, _ = cmdb.reconcile_and_upsert_ativo(
                host_name,
                {
                    "nome": host_name,
                    "descricao": (
                        f"Host ESXi | Cluster: {cluster_name} | DC: {dc_name}"
                    ),
                    "tipo_id": tipo_host_id,
                    "status_id": status_ativo_id,
                },
            )
            processed_hosts[host_name] = h_id
        host_id = processed_hosts[host_name]

        so_id = cmdb.get_or_create_so(vm.get("os_full_name", ""))
        amb_id = cmdb.infer_ambiente_id(vm_name, segments)
        desc = (
            f"vCPU: {vm['cpu_count']} | RAM: {vm['memory']}MB | "
            f"Cluster: {cluster_name} | SRM DR: {'Sim' if dr_protected else 'Não'} | "
            f"Redes: {', '.join(segments)}"
        )

        vm_id, action = cmdb.reconcile_and_upsert_ativo(
            vm_name,
            {
                "nome": vm_name,
                "descricao": desc,
                "tipo_id": tipo_vm_id,
                "ambiente_id": amb_id,
                "status_id": status_ativo_id,
                "sor_id": so_id,
            },
        )
        stats[action] += 1

        # Relacionamento de Hospedagem (sincronizado com o host atual: migrações
        # de host removem o vínculo antigo em vez de acumular relações obsoletas)
        hoa_acao, _ = cmdb.manter_hospedagem(
            vm_id, host_id, cmdb.tipos_rel["HOSPEDADO_EM"], f"Cluster {cluster_name}"
        )
        hosp_stats[hoa_acao] += 1

        # Sincronização de IPs (transferência de dono + desativação de ausentes)
        ips_vistos = {
            ip_obj["ip_address"]
            for ip_obj in vm.get("ip_addresses", [])
            if not ip_obj["ip_address"].startswith(("fe80:", "169.254."))
        }
        if ips_vistos or cmdb.ips_por_ativo.get(vm_id):
            res_ip = cmdb.sincronizar_ips(vm_id, ips_vistos, vm.get("default_gateway", ""))
            for k, v in res_ip.items():
                ip_stats[k] += v

    # Réplicas SRM (REPLICA_DE): mesmo nome (ou sufixo configurado) em DCs distintos,
    # ambos os lados marcados como protegidos
    protegidas_por_nome: Dict[str, List[dict]] = defaultdict(list)
    for vm in vms_data:
        if "SRM-com.vmware.vcDr:::protected" in vm.get("tag_keys", []):
            protegidas_por_nome[vm["name"].strip().lower()].append(vm)

    replica_stats = 0
    for nome_norm, duplas in protegidas_por_nome.items():
        if len(duplas) < 2:
            # tenta combinar com sufixos de réplica (nome-dr / nome-rp)
            stem = next(
                (nome_norm[:-len(suf)] for suf in REPLICA_NAME_SUFFIXES
                 if nome_norm.endswith(suf) and nome_norm[:-len(suf)] in protegidas_por_nome),
                None,
            )
            if stem and protegidas_por_nome.get(stem):
                duplas = protegidas_por_nome[stem] + duplas
            else:
                continue
        dcs = {vm["datacenter"]["entity_name"]: vm for vm in duplas}
        if len(dcs) < 2:
            continue
        dcs_ordenados = sorted(dcs)
        dc_origem, dc_destino = dcs_ordenados[0], dcs_ordenados[-1]
        vm_orig, vm_dest = dcs[dc_origem], dcs[dc_destino]
        origem_id = cmdb.resolve_ativo(vm_orig["name"], None)
        destino_id = cmdb.resolve_ativo(vm_dest["name"], None)
        if origem_id and destino_id and origem_id != destino_id:
            acao = cmdb.upsert_relacionamento(
                origem_id, destino_id, cmdb.tipos_rel["REPLICA_DE"],
                f"SRM: {dc_origem} -> {dc_destino}",
            )
            rel_por_categoria["REPLICA_DE"][acao] += 1
            replica_stats += 1

    # Etapa C: Processamento de Fluxos com agregação por (origem, destino, categoria)
    # e resolução cruzada (nome vRNI -> IP no CMDB -> descoberta física)
    unmanaged_discoveries = []
    seen_unknown_ips: Set[str] = set()

    deps_agregadas: Dict[Tuple[int, int, str], Set[str]] = defaultdict(set)
    dst_desconhecido_por_categoria: Dict[str, Set[int]] = defaultdict(set)

    for flow in flows_data:
        if (
            flow.get("traffic_type") == "INTERNET_TRAFFIC"
            or flow.get("firewall_action") != "ALLOW"
        ):
            continue

        src_vm_name = flow.get("source_vm", {}).get("entity_name")
        dst_vm_name = flow.get("destination_vm", {}).get("entity_name")
        src_ip = flow["source_ip"]["ip_address"]
        dst_ip = flow["destination_ip"]["ip_address"]
        port_num = flow["port"]["start"]

        # Resolve ID pelo nome da VM OU, em fallback, pelo IP já mapeado no CMDB
        src_id = cmdb.resolve_ativo(src_vm_name, src_ip)
        dst_id = cmdb.resolve_ativo(dst_vm_name, dst_ip)

        norm_port, svc_name = normalize_port(port_num, flow["port"].get("iana_name", ""))
        proto_port = f"{flow['protocol']}/{norm_port}"

        # Portas dinâmicas: ruído RPC/efêmero — nada de rel/serviço/discoveria
        if norm_port == "Dynamic-High-Ports":
            continue

        categoria = categoria_da_porta(port_num)

        # 1. IP de ORIGEM desconhecido (ignora sub-redes de usuário/VDI e portas de cliente)
        if not src_id and src_ip not in seen_unknown_ips:
            if not is_ignored_ip(src_ip) and port_num not in CLIENT_ONLY_PORTS:
                seen_unknown_ips.add(src_ip)
                dst_label = (
                    cmdb.ativos_by_id.get(dst_id, {}).get("nome")
                    if dst_id
                    else (dst_vm_name or dst_ip)
                )
                unmanaged_discoveries.append({
                    "acao": "criar_ativo_fisico",
                    "entidade": "ativos",
                    "campo": "ip",
                    "valor_proposto": (
                        f"{src_ip} (origem {categoria.lower()} -> {dst_label} via"
                        f" {proto_port})"
                    ),
                    "confianca": 0.75,
                })

        # 2. IP de DESTINO desconhecido (potencial servidor físico / Exadata / VIP)
        if not dst_id and dst_ip not in seen_unknown_ips:
            if not is_ignored_ip(dst_ip):
                seen_unknown_ips.add(dst_ip)
                src_label = (
                    cmdb.ativos_by_id.get(src_id, {}).get("nome")
                    if src_id
                    else (src_vm_name or src_ip)
                )
                unmanaged_discoveries.append({
                    "acao": "criar_ativo_fisico",
                    "entidade": "ativos",
                    "campo": "ip",
                    "valor_proposto": (
                        f"{dst_ip} (destino {categoria.lower()} consumido por"
                        f" {src_label} via {proto_port})"
                    ),
                    "confianca": 0.75,
                })

        # Registra Serviço no destino (deduplicação por ativo + nome)
        if dst_id:
            svc_key = (dst_id, svc_name.strip().upper())
            if svc_key not in cmdb.existing_services:
                try:
                    cmdb._post(
                        "/servicos/",
                        {
                            "nome": svc_name,
                            "tipo": proto_port[:20],
                            "host_id": dst_id,
                            "ativo_id": dst_id,
                        },
                    )
                    cmdb.existing_services.add(svc_key)
                except requests.exceptions.HTTPError as err:
                    detail = err.response.text[:200] if err.response is not None else ""
                    print(
                        f"[AVISO /servicos/] Falha ao registrar '{svc_name}' ({proto_port}) "
                        f"no ativo_id={dst_id}: HTTP {err.response.status_code} - {detail}"
                    )

        # Agrega dependência por (origem, destino, categoria) — POST único por par
        if src_id and dst_id and src_id != dst_id:
            deps_agregadas[(src_id, dst_id, categoria)].add(f"{proto_port} ({svc_name})")

    # Etapa C2: um relacionamento por par/categoria com descrição agregada
    for (src_id, dst_id, categoria), portas in deps_agregadas.items():
        descricao = ", ".join(sorted(portas))
        acao = cmdb.upsert_relacionamento(
            src_id, dst_id, cmdb.tipos_rel[categoria], descricao
        )
        rel_por_categoria[categoria][acao] += 1

    # Etapa D: Envio de ativos realmente desconhecidos para Reconciliação IA
    if unmanaged_discoveries and not DRY_RUN:
        cmdb._post(
            "/reconciliacoes/inferencia",
            {
                "nome": (
                    "Descoberta de Ativos Não Cadastrados via Aria Operations (vRNI)"
                ),
                "limiar": 0.9,
                "itens": unmanaged_discoveries,
            },
        )

    # ===== RESUMO =====
    print(f"[RESUMO] VMs -> Criadas: {stats['CREATED']} | Atualizadas: {stats['UPDATED']} | Sem alteração: {stats['UNCHANGED']}")
    print(f"[RESUMO] Hospedagem -> {dict(hosp_stats) or 'nada a processar'}")
    print(f"[RESUMO] IPs -> {dict(ip_stats) or 'nada a processar'}")
    for categoria, por_acao in sorted(rel_por_categoria.items()):
        print(f"[RESUMO] Relacionamentos {categoria}: {dict(por_acao)}")
    print(f"[RESUMO] Réplicas SRM vinculadas: {replica_stats}")
    print(f"[RESUMO] Serviços únicos mapeados: {len(cmdb.existing_services)} | Relacionamentos no estado: {len(cmdb.rels_index)}")
    print(f"[RESUMO] IPs desconhecidos enviados para reconciliação 4-olhos: {len(unmanaged_discoveries)}")


if __name__ == "__main__":
    main()
