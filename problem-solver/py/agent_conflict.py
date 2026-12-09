from collections import deque
import logging
import re

from sc_client import client
from sc_client.constants import sc_type
from sc_client.models import (
    ScAddr, ScConstruction, ScIdtfResolveParams,
    ScLinkContent, ScLinkContentType, ScTemplate,
)
from sc_kpm import ScAgentClassic, ScResult
from sc_kpm.utils.action_utils import (
    finish_action_with_status,
    generate_action_result,
    get_action_arguments,
)

logger = logging.getLogger("ConflictAgent")
_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")

ACTION_CLASS_IDTF = "action_check_conflict"
NREL_PROHIBITED_SUBPROCESS = "nrel_prohibited_subprocess"
NREL_IMPLICATION = "nrel_implication"
ATOMIC_FORMULA_IDTF = "atomic_logical_formula"
NREL_MAIN_IDTF = "nrel_main_idtf"
OPERATION_CLASS_IDTF = "concept_treatment_facility_operation"

AUXILIARY_LABELS = {
    "условие*", "объект*", "object*", "единица измерения*", "measure*",
    "максимальное значение*", "точное значение параметра",
    "множество всех точных значений параметра",
    "значение параметра, являющееся семейством классов эквивалентности, соответствующим некоторому отношению эквивалентности",
    "класс эквивалентности", "the exact value", "точная величина",
    "число", "множество чисел", "number", "measurement_of_fixed_measure",
    "измерение с фиксированной единицей измерения", "measurement of fixed measure",
    "exact_value", "основной идентификатор*", "подпроцесс*",
    "200", "200 cm3/g", "иловый индекс", "concept_sludge_volume_index",
    "concept_cubic_centimeter_per_gram",
}


def resolve_keynode_optional(idtf: str, *types) -> ScAddr | None:
    candidates = types if types else (
        sc_type.CONST_NODE_CLASS, sc_type.CONST_NODE_NON_ROLE,
        sc_type.CONST_NODE_ROLE, sc_type.CONST_NODE, sc_type.VAR_NODE,
    )
    for t in candidates:
        try:
            res = client.resolve_keynodes(ScIdtfResolveParams(idtf=idtf, type=t))
            if res and len(res) > 0 and res[0] and res[0].is_valid():
                return res[0]
        except Exception:
            continue
    return None


def get_direct_members(structure: ScAddr) -> list[ScAddr]:
    tpl = ScTemplate()
    tpl.triple(structure, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE)
    return [res.get(2) for res in client.search_by_template(tpl)
            if res.get(2) and res.get(2).is_valid()]


def collect_structure_elements(root_node: ScAddr) -> set[ScAddr]:
    elements: set[ScAddr] = set()
    queue = deque([root_node])
    visited: set[int] = set()
    while queue:
        current = queue.popleft()
        if not current or not current.is_valid() or current.value in visited:
            continue
        visited.add(current.value)
        members = get_direct_members(current)
        if not members:
            continue
        types = client.get_elements_types(*members)
        for member, t in zip(members, types):
            elements.add(member)
            if t.is_structure() and member.value not in visited:
                queue.append(member)
    return elements


def has_link_between(first: ScAddr, second: ScAddr) -> bool:
    t1 = ScTemplate()
    t1.triple(first, sc_type.VAR_ARC, second)
    if client.search_by_template(t1):
        return True
    t2 = ScTemplate()
    t2.triple(second, sc_type.VAR_ARC, first)
    return bool(client.search_by_template(t2))


def is_class_node(addr: ScAddr | None) -> bool:
    if not addr or not addr.is_valid():
        return False
    try:
        types = client.get_elements_types(addr)
        if types:
            t = types[0]
            if hasattr(t, "is_class") and t.is_class():
                return True
            if t in (sc_type.CONST_NODE_CLASS, sc_type.NODE_CLASS, sc_type.VAR_NODE_CLASS):
                return True
    except Exception:
        pass
    return False


def get_ru_main_idtf(addr: ScAddr | None) -> str | None:
    if not addr or not addr.is_valid():
        return None
    main_idtf_rel = resolve_keynode_optional(NREL_MAIN_IDTF, sc_type.CONST_NODE_NON_ROLE, sc_type.CONST_NODE)
    if main_idtf_rel is not None:
        tpl = ScTemplate()
        tpl.quintuple(addr, sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE_LINK, sc_type.VAR_PERM_POS_ARC, main_idtf_rel)
        for res in client.search_by_template(tpl):
            link_addr = res.get(2)
            if link_addr and link_addr.is_valid():
                types = client.get_elements_types(link_addr)
                if types and types[0].is_link():
                    contents = client.get_link_content(link_addr)
                    if contents and contents[0].data is not None:
                        text = str(contents[0].data).strip().strip('"')
                        if text and _CYRILLIC_RE.search(text):
                            return text
    return None


def _node_strings(addr: ScAddr) -> list[str]:
    values = []
    tpl = ScTemplate()
    tpl.triple(addr, sc_type.VAR_ARC, sc_type.VAR_NODE)
    for res in client.search_by_template(tpl):
        tgt = res.get(2)
        if not tgt or not tgt.is_valid():
            continue
        types = client.get_elements_types(tgt)
        if types and types[0].is_link():
            data = client.get_link_content(tgt)
            if data and data[0].data is not None:
                s = str(data[0].data).strip()
                if s and s not in values:
                    values.append(s)
    return values


def _is_auxiliary_node(node: ScAddr, prohibited_rel: ScAddr) -> bool:
    if node == prohibited_rel:
        return True
    for s in _node_strings(node):
        if s in AUXILIARY_LABELS or s.startswith(("nrel_", "rrel_")):
            return True
    return False


def _formula_contours(atomic_formula_node):
    contours = set()
    if atomic_formula_node is None or not atomic_formula_node.is_valid():
        return contours
    tpl = ScTemplate()
    tpl.triple(atomic_formula_node, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE)
    for res in client.search_by_template(tpl):
        cnt = res.get(2)
        if cnt and cnt.is_valid():
            contours.add(cnt.value)
    return contours


def _implication_targets(contour: ScAddr, impl_rel):
    targets = []
    if impl_rel is None or not impl_rel.is_valid():
        return targets
    tpl = ScTemplate()
    tpl.quintuple(contour, sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE, sc_type.VAR_PERM_POS_ARC, impl_rel)
    for res in client.search_by_template(tpl):
        tgt = res.get(2)
        if tgt and tgt.is_valid() and tgt not in targets:
            targets.append(tgt)
    return targets


def collect_pairs(prohibited_rel, atomic_formula_node):
    conflicts = []
    seen_keys = set()
    formula_ids = _formula_contours(atomic_formula_node)
    op_class = resolve_keynode_optional(OPERATION_CLASS_IDTF, sc_type.CONST_NODE_CLASS, sc_type.CONST_NODE)
    impl_rel = resolve_keynode_optional(NREL_IMPLICATION, sc_type.CONST_NODE_NON_ROLE, sc_type.CONST_NODE)

    contour_tpl = ScTemplate()
    contour_tpl.triple(sc_type.VAR_NODE, sc_type.VAR_PERM_POS_ARC, prohibited_rel)
    for cres in client.search_by_template(contour_tpl):
        contour = cres.get(0)
        if not contour or not contour.is_valid():
            continue
        if formula_ids and contour.value not in formula_ids:
            continue
        members = get_direct_members(contour)
        prohibited_nodes = []
        for member in members:
            if _is_auxiliary_node(member, prohibited_rel):
                continue
            has_internal_edge = any(other != member and has_link_between(member, other) for other in members)
            if has_internal_edge:
                continue
            out_tpl = ScTemplate()
            out_tpl.triple(member, sc_type.VAR_ARC, sc_type.VAR_NODE)
            has_outgoing = any(r.get(2) and r.get(2).is_valid() for r in client.search_by_template(out_tpl))
            if is_class_node(member) and has_outgoing:
                prohibited_nodes.append(member)
        if not prohibited_nodes:
            continue
        consequents = _implication_targets(contour, impl_rel)
        effect_node = None
        effect_keywords = ("вспухан", "процесс", "нарушен", "увелич", "снижен",
                           "превышен", "потер", "останов", "авари", "конфликт")
        substance_keywords = ("вода", "осадок", "ил")
        for cons in consequents:
            for c_member in get_direct_members(cons):
                if _is_auxiliary_node(c_member, prohibited_rel):
                    continue
                ru = (get_ru_main_idtf(c_member) or "").lower()
                if not ru:
                    continue
                if any(s in ru for s in substance_keywords) and not any(k in ru for k in effect_keywords):
                    continue
                if any(k in ru for k in effect_keywords):
                    effect_node = c_member
                    break
            if effect_node is not None:
                break
        if effect_node is None:
            continue
        active_op = op_class if (op_class and op_class.is_valid()) else None
        op_id = active_op.value if active_op else 0
        for pnode in prohibited_nodes:
            key = (op_id, pnode.value)
            if key not in seen_keys:
                seen_keys.add(key)
                conflicts.append((active_op, pnode, effect_node))
    return conflicts


def create_conflict_result_struct(pairs):
    if pairs:
        parts = []
        for op, p, eff in pairs:
            op_part = get_ru_main_idtf(op) or (str(op) if op else "активный процесс")
            p_part = get_ru_main_idtf(p) or str(p)
            eff_part = get_ru_main_idtf(eff) or str(eff) if eff else "—"
            parts.append(f"«{op_part}» + «{p_part}» -> {eff_part}")
        text = "; ".join(parts)
    else:
        text = "Конфликтов не обнаружено."
    constr = ScConstruction()
    constr.generate_node(sc_type.CONST_NODE_STRUCTURE, "res")
    constr.generate_link(sc_type.CONST_NODE_LINK, ScLinkContent(text, ScLinkContentType.STRING), "txt")
    constr.generate_connector(sc_type.CONST_COMMON_ARC, "res", "txt")
    return client.generate_elements(constr)[0]


class ConflictCheckAgent(ScAgentClassic):
    def __init__(self) -> None:
        super().__init__(ACTION_CLASS_IDTF)

    def on_event(self, event_element, event_connector, action_element) -> ScResult:
        try:
            prohibited_rel = resolve_keynode_optional(
                NREL_PROHIBITED_SUBPROCESS, sc_type.CONST_NODE_NON_ROLE, sc_type.CONST_NODE
            )
            if prohibited_rel is None:
                res_struct = create_conflict_result_struct([])
                generate_action_result(action_element, res_struct)
                finish_action_with_status(action_element, True)
                return ScResult.OK

            atomic_formula = resolve_keynode_optional(
                ATOMIC_FORMULA_IDTF, sc_type.CONST_NODE_CLASS, sc_type.CONST_NODE
            )
            all_pairs = collect_pairs(prohibited_rel, atomic_formula)
            args = get_action_arguments(action_element, 1)
            target_node = args[0] if args and args[0].is_valid() else None
            if target_node is not None:
                target_members = collect_structure_elements(target_node)
                matched = [
                    (op, p, eff) for op, p, eff in all_pairs
                    if p in target_members
                    or has_link_between(target_node, p)
                    or (op is not None and (op in target_members or has_link_between(target_node, op)))
                ]
            else:
                matched = all_pairs
            logger.info("Конфликтов в структуре: %d из %d глобальных", len(matched), len(all_pairs))
            res_struct = create_conflict_result_struct(matched)
            generate_action_result(action_element, res_struct)
            finish_action_with_status(action_element, True)
            return ScResult.OK
        except Exception:
            logger.exception("Ошибка в ConflictCheckAgent")
            finish_action_with_status(action_element, False)
            return ScResult.ERROR
