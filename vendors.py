from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import yaml


@dataclass
class TemplateField:
    name: str
    label: str
    default: str = ""
    placeholder: str = ""


@dataclass
class ConfigTemplate:
    id: str
    name: str
    desc: str
    fields: List[TemplateField]
    commands: List[str]

    def render(self, values: Dict[str, str]) -> List[str]:
        rendered: List[str] = []
        for line in self.commands:
            try:
                out = line.format(**values)
            except KeyError:
                out = line
            out = out.strip("\r\n")
            if out:
                rendered.append(out)
        return rendered


@dataclass
class VendorProfile:
    id: str
    name: str
    short: str
    default_baud: int
    paging_markers: List[str]
    error_patterns: List[str]
    hostname_regex: str
    disable_paging: List[str]
    enable_paging: List[str]
    show_run_cmd: str
    save_cmd: List[str]
    inspect_cmds: List[str]
    snippets: List[Dict[str, str]] = field(default_factory=list)
    templates: List[ConfigTemplate] = field(default_factory=list)

    def has_error(self, text: str) -> Optional[str]:
        cleaned = text.replace("\r", "")
        for pat in self.error_patterns:
            if re.search(pat, cleaned, re.IGNORECASE | re.MULTILINE):
                return pat
        return None

    def extract_hostname(self, text: str) -> Optional[str]:
        cleaned = text.replace("\r", "")
        matches = re.findall(self.hostname_regex, cleaned, re.MULTILINE)
        if matches:
            name = matches[-1].strip()
            if name and len(name) <= 32:
                return name
        return None


def _load_vendor_file(path: str) -> VendorProfile:
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    templates: List[ConfigTemplate] = []
    for t in data.get("templates", []):
        fields = [
            TemplateField(
                name=fld["name"],
                label=fld.get("label", fld["name"]),
                default=str(fld.get("default", "")),
                placeholder=str(fld.get("placeholder", "")),
            )
            for fld in t.get("fields", [])
        ]
        templates.append(
            ConfigTemplate(
                id=t["id"],
                name=t["name"],
                desc=t.get("desc", ""),
                fields=fields,
                commands=list(t.get("commands", [])),
            )
        )

    return VendorProfile(
        id=data["id"],
        name=data["name"],
        short=data["short"],
        default_baud=int(data.get("default_baud", 9600)),
        paging_markers=list(data.get("paging_markers", ["--More--"])),
        error_patterns=list(data.get("error_patterns", [])),
        hostname_regex=data.get("hostname_regex", r"^([A-Za-z0-9_.\-]+)[>#]"),
        disable_paging=list(data.get("disable_paging", [])),
        enable_paging=list(data.get("enable_paging", [])),
        show_run_cmd=data.get("show_run_cmd", "show running-config"),
        save_cmd=list(data.get("save_cmd", [])),
        inspect_cmds=list(data.get("inspect_cmds", [])),
        snippets=list(data.get("snippets", [])),
        templates=templates,
    )


def load_vendors(templates_dir: str) -> List[VendorProfile]:
    order = ["cisco.yaml", "ruijie.yaml", "huawei.yaml"]
    vendors: List[VendorProfile] = []
    seen = set()
    for fname in order:
        p = os.path.join(templates_dir, fname)
        if os.path.isfile(p):
            vendors.append(_load_vendor_file(p))
            seen.add(fname)
    if os.path.isdir(templates_dir):
        for fname in sorted(os.listdir(templates_dir)):
            if fname.endswith((".yaml", ".yml")) and fname not in seen:
                vendors.append(_load_vendor_file(os.path.join(templates_dir, fname)))
    return vendors
