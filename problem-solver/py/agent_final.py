import logging
from sc_client.client import generate_elements, get_link_content, search_by_template
from sc_client.constants import sc_type
from sc_client.models import ScAddr, ScConstruction, ScTemplate
from sc_kpm import ScAgentClassic, ScKeynodes, ScResult
from sc_kpm.utils.action_utils import (
    CommonIdentifiers, execute_agent, finish_action_with_status,
    generate_action_result, get_action_arguments,
)

logger = logging.getLogger("FinalRecommendationAgent")


class FinalRecommendationAgent(ScAgentClassic):
    def __init__(self) -> None:
        super().__init__("action_final_recommendation")

    @staticmethod
    def get_ru_idtf(node: ScAddr) -> str:
        nrel_main_idtf = ScKeynodes.resolve("nrel_main_idtf", None)
        lang_ru = ScKeynodes.resolve("lang_ru", None)
        if not node or not node.is_valid() or not nrel_main_idtf:
            return ""
        t = ScTemplate()
        t.quintuple(node, sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE_LINK >> "_l", sc_type.VAR_PERM_POS_ARC, nrel_main_idtf)
        for r in search_by_template(t) or []:
            lnk = r.get("_l")
            txt = str(get_link_content(lnk)[0].data).strip().strip('"')
            if lang_ru and lang_ru.is_valid():
                tr = ScTemplate()
                tr.triple(lang_ru, sc_type.VAR_PERM_POS_ARC, lnk)
                if search_by_template(tr):
                    return txt
        return ""

    def find_facility_name(self, target_struct: ScAddr | None) -> str:
        if not target_struct or not target_struct.is_valid():
            return "не указано"
        rrel_mand = ScKeynodes.resolve("rrel_mandatory_parameter", None)
        tm = ScTemplate()
        tm.triple(target_struct, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE >> "_m")
        for r in search_by_template(tm) or []:
            tc = ScTemplate()
            tc.triple(sc_type.VAR_NODE_CLASS >> "_cls", sc_type.VAR_PERM_POS_ARC, r.get("_m"))
            for rc in search_by_template(tc) or []:
                cls = rc.get("_cls")
                if rrel_mand and rrel_mand.is_valid():
                    tr = ScTemplate()
                    tr.quintuple(cls, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE, sc_type.VAR_PERM_POS_ARC, rrel_mand)
                    if search_by_template(tr):
                        return self.get_ru_idtf(cls) or str(cls)
        return "не найдено"

    @staticmethod
    def get_action_results(action_node: ScAddr) -> list[ScAddr]:
        nrel_result = ScKeynodes.resolve("nrel_result", None)
        if not action_node or not action_node.is_valid() or not nrel_result:
            return []
        t = ScTemplate()
        t.quintuple(action_node, sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE >> "_res", sc_type.VAR_PERM_POS_ARC, nrel_result)
        return [r.get("_res") for r in (search_by_template(t) or []) if r.get("_res")]

    def run_sub_agent(self, agent_name: str, action_idtf: str, target: ScAddr | None = None) -> list[ScAddr]:
        logger.info("%s:", agent_name)
        args = {target: False} if target is not None else {}
        action_node, _ = execute_agent(arguments=args, concepts=[CommonIdentifiers.ACTION, action_idtf], wait_time=25)
        return self.get_action_results(action_node)

    def on_event(self, event_element: ScAddr, event_connector: ScAddr, action_element: ScAddr) -> ScResult:
        try:
            args = get_action_arguments(action_element, 1)
            target = args[0] if args and args[0].is_valid() else None
            facility = self.find_facility_name(target)
            logger.info("АГЕНТ ИТОГОВЫХ РЕКОМЕНДАЦИЙ (Сооружение: %s):", facility)

            collected: list[ScAddr] = []
            if target:
                collected.extend(self.run_sub_agent("АГЕНТ ПРОВЕРКИ КРИТЕРИЕВ ОБОРУДОВАНИЯ", "action_check_equipment_criteria", target))
                collected.extend(self.run_sub_agent("АГЕНТ ПРОВЕРКИ КОНФЛИКТОВ", "action_check_conflict", target))
            collected.extend(self.run_sub_agent("АГЕНТ ВАЛИДАЦИИ ПОКАЗАНИЙ ДАТЧИКОВ", "action_validate_sensors", target))
            collected.extend(self.run_sub_agent("АГЕНТ ПРОВЕРКИ ПЕРИОДИЧНОСТИ", "action_check_periodicity", target))

            constr = ScConstruction()
            constr.generate_node(sc_type.CONST_NODE_STRUCTURE, "final_struct")
            for el in collected:
                if el and el.is_valid():
                    constr.generate_connector(sc_type.CONST_PERM_POS_ARC, "final_struct", el)

            final_struct = generate_elements(constr)[0]
            generate_action_result(action_element, final_struct)
            finish_action_with_status(action_element, True)
            logger.info("Итоговая структура сформирована: %s", final_struct)
            return ScResult.OK
        except Exception:
            logger.exception("Ошибка в FinalRecommendationAgent")
            finish_action_with_status(action_element, False)
            return ScResult.ERROR
