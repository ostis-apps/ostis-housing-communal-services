import logging
import re
from collections import deque

from sc_client.client import get_elements_types, get_link_content, search_by_template
from sc_client.constants import sc_type
from sc_client.models import ScAddr, ScTemplate

from sc_kpm import ScAgentClassic, ScKeynodes, ScModule, ScResult, ScServer
from sc_kpm.sc_sets import ScStructure
from sc_kpm.utils import generate_connector, generate_node
from sc_kpm.utils.action_utils import (
    finish_action_with_status,
    generate_action_result,
    get_action_arguments,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    datefmt="[%d-%b-%y %H:%M:%S]",
)
for logger_name in ("sc_client", "sc_kpm", "websocket", "urllib3"):
    logging.getLogger(logger_name).setLevel(logging.WARNING)

SC_SERVER_URL = "ws://localhost:8090/ws_json"
ACTION_CLASS_IDTF = "action_check_equipment_criteria"

RREL_MANDATORY_PARAMETER = "rrel_mandatory_parameter"
RREL_ALLOWED_PARAMETER = "rrel_allowed_parameter"
RREL_HAS_PARAMETER = "rrel_has_parameter"
NREL_INCLUSION = "nrel_inclusion"
NREL_MAIN_IDTF = "nrel_main_idtf"

CONCEPT_STRUCTURE_VALID = "concept_structure_valid"
CONCEPT_STRUCTURE_INVALID = "concept_structure_invalid"
CONCEPT_MISSING_PARAMETER = "concept_missing_parameter"
CONCEPT_SEMANTIC_CONTRADICTION = "concept_semantic_contradiction"

MAX_INCLUSION_DEPTH = 3
SYS_IDTF_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

PARAM_KEYWORDS = (
    "param", "parameter", "fact", "value", "measure", "frequency", "periodicity",
    "thickness", "accumulation", "removal", "volume", "dose", "concentration", "rate",
    "параметр", "толщин", "слой", "объём", "объем", "доза", "дозы", "расход",
    "концентрац", "скорост", "потер", "напор",
)

GENERIC_NON_PARAM_KEYWORDS = (
    "слой жира",
    "grease_layer",
    "показатель",
    "parameter_concept",
    "concept_parameter",
)

PARAMETER_EQUIVALENTS: tuple[frozenset[str], ...] = (
    frozenset({
        "объём осадка",
        "объем осадка",
        "concept_accumulation_in_working_chamber",
        "fact_accumulation_in_working_chamber",
    }),
)


class EquipmentCriteriaAgent(ScAgentClassic):
    def __init__(self) -> None:
        super().__init__(ACTION_CLASS_IDTF)
        self._reset_caches()

    def _reset_caches(self) -> None:
        self._direct_classes_cache: dict[ScAddr, list[ScAddr]] = {}
        self._inclusion_cache: dict[ScAddr, list[ScAddr]] = {}
        self._idtf_cache: dict[ScAddr, str] = {}
        self._sys_idtf_cache: dict[ScAddr, str] = {}
        self._known_idtf_addrs: dict[str, ScAddr | None] = {}

    def on_event(self, event_element, event_connector, action_element) -> ScResult:
        result = self.run(action_element)
        finish_action_with_status(action_element, result == ScResult.OK)
        if result != ScResult.OK:
            self.logger.warning("Agent finished unsuccessfully")
        return result

    def _resolve_known_name(self, name: str) -> ScAddr | None:
        if name in self._known_idtf_addrs:
            return self._known_idtf_addrs[name]
        if not SYS_IDTF_PATTERN.match(name):
            self._known_idtf_addrs[name] = None
            return None
        resolved = self.resolve_keynode_optional(name)
        self._known_idtf_addrs[name] = resolved
        return resolved

    def get_param_aliases(self, addr: ScAddr) -> set[str]:
        aliases: set[str] = set()
        sys_idtf = self.get_system_idtf(addr)
        if sys_idtf:
            aliases.add(sys_idtf)
        formatted = self.format_addr(addr)
        if "[" in formatted and "]" in formatted:
            main_label = formatted.split("[", 1)[1].rsplit("]", 1)[0].strip().lower()
            if main_label:
                aliases.add(main_label)
        for group in PARAMETER_EQUIVALENTS:
            for candidate_name in group:
                resolved = self._resolve_known_name(candidate_name)
                if resolved is not None and resolved == addr:
                    aliases.add(candidate_name)
        expanded: set[str] = set(aliases)
        for group in PARAMETER_EQUIVALENTS:
            if aliases & group:
                expanded |= group
        return expanded

    def is_equivalent_to_any(self, addr: ScAddr, candidates: set[ScAddr]) -> bool:
        if addr in candidates:
            return True
        addr_aliases = self.get_param_aliases(addr)
        if not addr_aliases:
            return False
        for cand in candidates:
            if addr_aliases & self.get_param_aliases(cand):
                return True
        return False

    def evaluate_structures(
        self,
        root_structures: list[ScAddr],
        scope_label: str | None = None,
        action_node: ScAddr | None = None,
    ) -> tuple[ScResult, ScAddr | None]:
        self._reset_caches()
        if not root_structures:
            self.logger.error("Не переданы входные структуры для проверки.")
            return ScResult.ERROR_INVALID_PARAMS, None

        structure_members: set[ScAddr] = set()
        for root_struct in root_structures:
            structure_members.update(self.collect_structure_elements(root_struct))

        if not structure_members:
            self.logger.error("Входная структура пуста.")
            return ScResult.ERROR_INVALID_PARAMS, None

        # <<< ИЗМЕНЕНО: проверяем каждый элемент структуры отдельно против его класса
        all_missing: list[ScAddr] = []
        all_contradictory: list[ScAddr] = []
        facility_nodes: list[ScAddr] = []
        any_checked = False

        for elem in structure_members:
            elem_classes = self.get_direct_classes(elem)
            if not elem_classes:
                continue
            hierarchy = self.expand_class_hierarchy(elem_classes, self.resolve_keynode_optional(NREL_INCLUSION))
            rrel_mandatory = self.resolve_keynode_optional(RREL_MANDATORY_PARAMETER)
            rrel_allowed = self.resolve_keynode_optional(RREL_ALLOWED_PARAMETER)
            if not rrel_mandatory:
                continue
            mandatory_params = self.get_role_targets_for_classes(hierarchy, rrel_mandatory, self.resolve_keynode_optional(NREL_INCLUSION))
            if not mandatory_params:
                continue

            any_checked = True
            facility_nodes.append(elem)
            extra_allowed = self.get_role_targets_for_classes(hierarchy, rrel_allowed, self.resolve_keynode_optional(NREL_INCLUSION))
            allowed_params = set(mandatory_params) | set(extra_allowed)

            detected_params, present_classes = self.collect_structure_parameters(
                target_node=elem,
                structure_members=structure_members,
                rules_classes=hierarchy,
                allowed_params=allowed_params,
            )

            elem_missing = [p for p in mandatory_params if not self.is_equivalent_to_any(p, present_classes)]
            elem_contradictory = [p for p in detected_params if not self.is_equivalent_to_any(p, allowed_params)]

            for p in elem_missing:
                if p not in all_missing:
                    all_missing.append(p)
            for p in elem_contradictory:
                if p not in all_contradictory:
                    all_contradictory.append(p)

        if not any_checked:
            self.logger.error("Не найдено ни одного элемента с rrel_mandatory_parameter.")
            return ScResult.ERROR_INVALID_PARAMS, None

        is_valid = not all_missing and not all_contradictory

        result_structure = self.build_result_structure(
            facility_node=facility_nodes[0] if facility_nodes else list(structure_members)[0],
            missing_params=all_missing,
            contradictory_params=all_contradictory,
        )
        if action_node is not None:
            generate_action_result(action_node, result_structure)

        label = scope_label or ", ".join(self.format_addr(s) for s in root_structures)
        if is_valid:
            self.logger.info("%s -> ВАЛИДНА (результат: %s)", label, result_structure)
        else:
            self.logger.warning("%s -> НЕВАЛИДНА (результат: %s)", label, result_structure)
            if all_missing:
                self.logger.warning("Не хватает обязательных: %s",
                                    ", ".join(self.format_addr(p) for p in all_missing))
            if all_contradictory:
                self.logger.warning("Недопустимые: %s",
                                    ", ".join(self.format_addr(p) for p in all_contradictory))

        return ScResult.OK, result_structure

    def run(self, action_node: ScAddr) -> ScResult:
        try:
            input_arguments = get_action_arguments(action_node, 1)
            if not input_arguments or not input_arguments[0]:
                self.logger.error("Input structure was not provided")
                return ScResult.ERROR_INVALID_PARAMS
            result, _ = self.evaluate_structures(
                root_structures=[input_arguments[0]],
                action_node=action_node,
            )
            return result
        except Exception:
            self.logger.exception("Error while checking equipment criteria")
            return ScResult.ERROR_INVALID_PARAMS

    @staticmethod
    def get_direct_members(structure: ScAddr) -> list[ScAddr]:
        template = ScTemplate()
        template.triple(structure, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE)
        return [res.get(2) for res in search_by_template(template)]

    def collect_structure_elements(self, root_structure: ScAddr) -> set[ScAddr]:
        elements: set[ScAddr] = set()
        queue = deque([root_structure])
        visited: set[ScAddr] = set()
        while queue:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)
            members = self.get_direct_members(current)
            if not members:
                continue
            member_types = get_elements_types(*members)
            for member, member_type in zip(members, member_types):
                elements.add(member)
                if member_type.is_structure() and member not in visited:
                    queue.append(member)
        return elements

    def get_direct_classes(self, node: ScAddr) -> list[ScAddr]:
        if node in self._direct_classes_cache:
            return self._direct_classes_cache[node]
        template = ScTemplate()
        template.triple(sc_type.VAR_NODE_CLASS, sc_type.VAR_PERM_POS_ARC, node)
        classes: list[ScAddr] = []
        for res in search_by_template(template):
            src = res.get(0)
            if src not in classes:
                classes.append(src)
        self._direct_classes_cache[node] = classes
        return classes

    def get_superclasses_by_inclusion(self, cls: ScAddr, inclusion_rel: ScAddr | None) -> list[ScAddr]:
        if inclusion_rel is None:
            return []
        if cls in self._inclusion_cache:
            return self._inclusion_cache[cls]
        inc_tpl = ScTemplate()
        inc_tpl.quintuple(sc_type.VAR_NODE, sc_type.VAR_COMMON_ARC, cls,
                          sc_type.VAR_PERM_POS_ARC, inclusion_rel)
        parents: list[ScAddr] = []
        for res in search_by_template(inc_tpl):
            parent_cls = res.get(0)
            if parent_cls not in parents:
                parents.append(parent_cls)
        self._inclusion_cache[cls] = parents
        return parents

    def expand_class_hierarchy(self, base_classes: list[ScAddr], inclusion_rel: ScAddr | None,
                               max_depth: int = MAX_INCLUSION_DEPTH) -> list[ScAddr]:
        expanded: list[ScAddr] = []
        queue: deque[tuple[ScAddr, int]] = deque((cls, 0) for cls in base_classes)
        visited: set[ScAddr] = set()
        while queue:
            cls, depth = queue.popleft()
            if cls in visited:
                continue
            visited.add(cls)
            if cls not in expanded:
                expanded.append(cls)
            if depth >= max_depth:
                continue
            for parent_cls in self.get_superclasses_by_inclusion(cls, inclusion_rel):
                if parent_cls not in visited:
                    queue.append((parent_cls, depth + 1))
        return expanded

    def get_role_targets_for_classes(self, classes: list[ScAddr], role_relation: ScAddr | None,
                                     inclusion_rel: ScAddr | None) -> list[ScAddr]:
        if role_relation is None:
            return []
        classes_to_check = self.expand_class_hierarchy(classes, inclusion_rel)
        targets: list[ScAddr] = []
        for cls in classes_to_check:
            tpl = ScTemplate()
            tpl.quintuple(cls, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE,
                          sc_type.VAR_PERM_POS_ARC, role_relation)
            for res in search_by_template(tpl):
                target = res.get(2)
                if target not in targets:
                    targets.append(target)
        return targets

    def get_system_idtf(self, addr: ScAddr) -> str:
        if addr in self._sys_idtf_cache:
            return self._sys_idtf_cache[addr]
        idtf = ""
        try:
            resolved = ScKeynodes.resolve_idtf(addr) if hasattr(ScKeynodes, "resolve_idtf") else None
            if resolved:
                idtf = str(resolved)
        except Exception:
            idtf = ""
        if not idtf:
            formatted = self.format_addr(addr)
            if "[" in formatted and "]" in formatted:
                idtf = formatted.split("[", 1)[1].rsplit("]", 1)[0]
        lowered = idtf.strip().lower()
        self._sys_idtf_cache[addr] = lowered
        return lowered

    def looks_like_specific_parameter(self, addr: ScAddr, allowed_params: set[ScAddr]) -> bool:
        if self.is_equivalent_to_any(addr, allowed_params):
            return True
        types = get_elements_types(addr)
        if types and (types[0].is_structure() or types[0].is_link()):
            return False
        name = self.get_system_idtf(addr)
        if not name or any(bad in name for bad in GENERIC_NON_PARAM_KEYWORDS):
            return False
        if name.startswith(("результат проверки", "предметная область", "раздел.", "агентная")):
            return False
        return any(word in name for word in PARAM_KEYWORDS)

    def collect_structure_parameters(self, target_node: ScAddr, structure_members: set[ScAddr],
                                     rules_classes: list[ScAddr], allowed_params: set[ScAddr]):
        detected_params: list[ScAddr] = []
        present_all: set[ScAddr] = set()
        inclusion_rel = self.resolve_keynode_optional(NREL_INCLUSION)
        rules_set = set(rules_classes)

        def register_element_and_classes(node: ScAddr, collect_detected: bool) -> None:
            present_all.add(node)
            direct_cls = [c for c in self.get_direct_classes(node) if c != target_node]
            expanded_cls = self.expand_class_hierarchy(direct_cls, inclusion_rel)
            for cls in expanded_cls:
                present_all.add(cls)
                if not collect_detected or cls in rules_set or cls in detected_params:
                    continue
                if self.looks_like_specific_parameter(cls, allowed_params):
                    detected_params.append(cls)
            if collect_detected and node not in rules_set and node not in detected_params:
                if self.looks_like_specific_parameter(node, allowed_params):
                    detected_params.append(node)

        for member in structure_members:
            register_element_and_classes(member, collect_detected=True)

        return detected_params, present_all

    def build_result_structure(self, facility_node: ScAddr, missing_params: list[ScAddr],
                               contradictory_params: list[ScAddr]) -> ScAddr:
        has_errors = bool(missing_params or contradictory_params)
        status_node = generate_node(sc_type.CONST_NODE)
        status_class_idtf = CONCEPT_STRUCTURE_INVALID if has_errors else CONCEPT_STRUCTURE_VALID
        status_class = self.resolve_keynode_optional(status_class_idtf)

        arc_facility_status = generate_connector(sc_type.CONST_COMMON_ARC, facility_node, status_node)
        elements_to_add: list[ScAddr] = [status_node, facility_node, arc_facility_status]

        if status_class is not None:
            arc_status = generate_connector(sc_type.CONST_PERM_POS_ARC, status_class, status_node)
            elements_to_add.extend([status_class, arc_status])

        missing_class = self.resolve_keynode_optional(CONCEPT_MISSING_PARAMETER)
        for missing_param in missing_params:
            elements_to_add.append(missing_param)
            if missing_class is not None:
                arc_missing = generate_connector(sc_type.CONST_PERM_POS_ARC, missing_class, missing_param)
                elements_to_add.extend([missing_class, arc_missing])

        contradiction_class = self.resolve_keynode_optional(CONCEPT_SEMANTIC_CONTRADICTION)
        for bad_param in contradictory_params:
            elements_to_add.append(bad_param)
            if contradiction_class is not None:
                arc_bad = generate_connector(sc_type.CONST_PERM_POS_ARC, contradiction_class, bad_param)
                elements_to_add.extend([contradiction_class, arc_bad])

        result_structure = ScStructure(*elements_to_add)
        return result_structure.set_node

    @staticmethod
    def resolve_keynode_optional(identifier: str) -> ScAddr | None:
        try:
            keynode = ScKeynodes.resolve(identifier, None)
        except Exception:
            return None
        if not keynode or not keynode.is_valid():
            return None
        return keynode

    def format_addr(self, addr: ScAddr) -> str:
        if addr in self._idtf_cache:
            return self._idtf_cache[addr]
        main_idtf_rel = self.resolve_keynode_optional(NREL_MAIN_IDTF)
        if main_idtf_rel is None:
            return str(addr)
        tpl = ScTemplate()
        tpl.quintuple(addr, sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE_LINK,
                      sc_type.VAR_PERM_POS_ARC, main_idtf_rel)
        results = search_by_template(tpl)
        if results:
            link_addr = results[0].get(2)
            link_types = get_elements_types(link_addr)
            if link_types and link_types[0].is_link():
                contents = get_link_content(link_addr)
                if contents and contents[0].data is not None:
                    formatted = f"{addr} [{contents[0].data}]"
                    self._idtf_cache[addr] = formatted
                    return formatted
        formatted = str(addr)
        self._idtf_cache[addr] = formatted
        return formatted


def main() -> None:
    server = ScServer(SC_SERVER_URL)
    with server.start():
        agent = EquipmentCriteriaAgent()
        server.add_modules(ScModule(agent))
        server.register_modules()
        logging.info("EquipmentCriteriaAgent запущен")
        server.serve()


if __name__ == "__main__":
    main()
