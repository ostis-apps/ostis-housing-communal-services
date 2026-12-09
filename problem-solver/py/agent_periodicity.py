import logging

from sc_client.client import (
    search_by_template, generate_elements,
    get_link_content, resolve_keynodes, get_elements_types,
)
from sc_client.constants import sc_type
from sc_client.models import (
    ScAddr, ScTemplate, ScConstruction,
    ScLinkContent, ScLinkContentType,
)
from sc_kpm import ScAgentClassic, ScResult
from sc_kpm.utils.action_utils import (
    execute_agent, CommonIdentifiers,
    finish_action_with_status, generate_action_result,
)

log = logging.getLogger("agent_periodicity")
ARC_ALL = (sc_type.VAR_PERM_POS_ARC, sc_type.VAR_COMMON_ARC)


def resolve_kn():
    def one(idtf, t):
        r = resolve_keynodes({'idtf': idtf, 'type': t})
        return r[0] if r else None
    return {
        'nrel_max_value': one('nrel_max_value', sc_type.CONST_NODE_NON_ROLE),
        'nrel_min_value': one('nrel_min_value', sc_type.CONST_NODE_NON_ROLE),
        'nrel_sensor_reading': one('nrel_sensor_reading', sc_type.CONST_NODE_NON_ROLE),
        'concept_norm_ok': one('concept_norm_ok', sc_type.CONST_NODE_CLASS),
        'concept_violated_periodicity': one('concept_violated_periodicity', sc_type.CONST_NODE_CLASS),
        'concept_decreased_parameter_value': one('concept_decreased_parameter_value', sc_type.CONST_NODE_CLASS),
        'nrel_fact_measurement': one('nrel_fact_measurement', sc_type.CONST_NODE_NON_ROLE),
        'nrel_main_idtf': one('nrel_main_idtf', sc_type.CONST_NODE_NON_ROLE),
        'lang_ru': one('lang_ru', sc_type.CONST_NODE_CLASS),
        'nrel_measure': one('nrel_measure', sc_type.CONST_NODE_NON_ROLE),
        'action_parameter_deviation': one('action_parameter_deviation', sc_type.CONST_NODE_CLASS),
    }


def get_russian_name(node, KN):
    t = ScTemplate()
    t.triple(node >> '_n', sc_type.VAR_COMMON_ARC >> '_arc', sc_type.VAR_NODE_LINK >> '_link')
    res = search_by_template(t)
    units = {'м', 'мм', 'см', 'кг', 'г', '°C', 'C', '%', 'с', 'мин', 'дн', 'день', 'дней', 'сут', 'суток'}
    for r in res:
        link = r.get('_link')
        c = get_link_content(link)
        txt = str(c[0].data).strip('"') if c else "<пусто>"
        t_lang = ScTemplate()
        t_lang.triple(KN['lang_ru'] >> '_lang', sc_type.VAR_PERM_POS_ARC, link >> '_l')
        has_lang = bool(search_by_template(t_lang))
        if not has_lang:
            t_lang2 = ScTemplate()
            t_lang2.triple(link >> '_l', sc_type.VAR_PERM_POS_ARC, KN['lang_ru'] >> '_lang')
            has_lang = bool(search_by_template(t_lang2))
        if not has_lang:
            continue
        if not txt or txt in units:
            continue
        if txt.replace('.', '').replace(',', '').isdigit():
            continue
        return txt
    return ""


def read_number(link_addr):
    try:
        contents = get_link_content(link_addr)
        if not contents:
            return None
        s = str(contents[0].data).strip().strip('"').strip("'").replace(',', '.')
        return float(s)
    except Exception:
        return None


def find_indicator(fact_node):
    t1 = ScTemplate()
    t1.triple(fact_node >> '_f', sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE_SUPERCLASS >> '_indicator')
    res1 = search_by_template(t1)
    if res1:
        return res1[0].get('_indicator')
    t2 = ScTemplate()
    t2.triple(sc_type.VAR_NODE_SUPERCLASS >> '_indicator', sc_type.VAR_PERM_POS_ARC, fact_node >> '_f')
    res2 = search_by_template(t2)
    if res2:
        return res2[0].get('_indicator')
    return None


def find_norm_value(indicator, relation_addr, KN):
    if relation_addr is None:
        return None
    t_sub = ScTemplate()
    t_sub.triple(indicator >> '_ind', sc_type.VAR_PERM_POS_ARC >> '_a1', sc_type.VAR_NODE_CLASS >> '_meas_class')
    res_sub = search_by_template(t_sub) or []
    candidates = [r.get('_meas_class') for r in res_sub] + [indicator]
    found_norms = []
    for cand in candidates:
        t_out = ScTemplate()
        t_out.triple(cand >> '_c', sc_type.UNKNOWN >> '_arc_val', sc_type.UNKNOWN >> '_target')
        for r in search_by_template(t_out) or []:
            arc_val = r.get('_arc_val')
            target = r.get('_target')
            t_rel = ScTemplate()
            t_rel.triple(relation_addr >> '_rel', sc_type.UNKNOWN >> '_arc_rel', arc_val >> '_av')
            if not search_by_template(t_rel):
                continue
            val = read_number(target)
            if val is not None:
                found_norms.append(val)
                continue
            t_inner = ScTemplate()
            t_inner.triple(target, sc_type.UNKNOWN, sc_type.VAR_NODE_LINK >> '_link')
            for ri in search_by_template(t_inner) or []:
                val = read_number(ri.get('_link'))
                if val is not None:
                    found_norms.append(val)
    if not found_norms:
        return None
    if relation_addr == KN.get('nrel_max_value'):
        return min(found_norms)
    if relation_addr == KN.get('nrel_min_value'):
        return max(found_norms)
    return found_norms[0]


def build_result_structure(fact, indicator, ind_name, verdict_class, sensor, KN, line: str):
    """Структура как в исходнике + дополнительный line_link."""
    constr = ScConstruction()
    constr.generate_node(sc_type.CONST_NODE_STRUCTURE, 'out_struct')

    link_text = f'результат проверки периодичности для показателя: "{ind_name}"'
    constr.generate_link(sc_type.CONST_NODE_LINK, ScLinkContent(link_text, ScLinkContentType.STRING), 'name_link')
    constr.generate_connector(sc_type.CONST_COMMON_ARC, 'out_struct', 'name_link', 'idtf_arc')
    constr.generate_connector(sc_type.CONST_PERM_POS_ARC, KN['nrel_main_idtf'], 'idtf_arc')
    constr.generate_connector(sc_type.CONST_PERM_POS_ARC, KN['lang_ru'], 'name_link')

    constr.generate_link(sc_type.CONST_NODE_LINK, ScLinkContent(line, ScLinkContentType.STRING), 'line_link')
    constr.generate_connector(sc_type.CONST_COMMON_ARC, 'out_struct', 'line_link')

    nodes = {fact, indicator}
    arcs = set()
    for arc_type in (sc_type.VAR_PERM_POS_ARC, sc_type.VAR_COMMON_ARC):
        t = ScTemplate()
        t.triple(fact, arc_type >> '_arc', sc_type.UNKNOWN >> '_target')
        for r in search_by_template(t) or []:
            target, arc = r.get('_target'), r.get('_arc')
            ts = get_elements_types(target) if target else []
            if target != sensor and not (ts and ts[0].is_structure()):
                nodes.add(target)
                arcs.add(arc)
        t2 = ScTemplate()
        t2.triple(sc_type.UNKNOWN >> '_source', arc_type >> '_arc', fact)
        for r in search_by_template(t2) or []:
            source, arc = r.get('_source'), r.get('_arc')
            ts = get_elements_types(source) if source else []
            if source != sensor and not (ts and ts[0].is_structure()):
                nodes.add(source)
                arcs.add(arc)
    t_ind = ScTemplate()
    t_ind.triple(indicator, sc_type.VAR_PERM_POS_ARC >> '_arc', sc_type.VAR_NODE_CLASS >> '_sub')
    for r in search_by_template(t_ind) or []:
        if r.get('_sub') in nodes:
            arcs.add(r.get('_arc'))
    for n in nodes:
        constr.generate_connector(sc_type.CONST_PERM_POS_ARC, 'out_struct', n)
    for a in arcs:
        constr.generate_connector(sc_type.CONST_PERM_POS_ARC, 'out_struct', a)

    constr.generate_connector(sc_type.CONST_PERM_POS_ARC, verdict_class, 'out_struct')
    return generate_elements(constr)[0]


def process_sensor(sensor, KN):
    t_fact = ScTemplate()
    t_fact.quintuple(sensor >> '_s', sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE >> '_fact',
                     sc_type.VAR_PERM_POS_ARC, KN['nrel_sensor_reading'] >> '_rel')
    res_fact = search_by_template(t_fact)
    if not res_fact:
        return []
    created = []
    for r_fact in res_fact:
        fact = r_fact.get('_fact')
        t_data = ScTemplate()
        t_data.quintuple(fact >> '_f', sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE >> '_val_node',
                         sc_type.VAR_PERM_POS_ARC, KN['nrel_fact_measurement'] >> '_m_rel')
        res_data = search_by_template(t_data)
        if not res_data:
            continue
        fact_val = None
        for rd in res_data:
            vn = rd.get('_val_node')
            for arc_type in ARC_ALL:
                t_link = ScTemplate()
                t_link.triple(vn >> '_v', arc_type >> '_a', sc_type.VAR_NODE_LINK >> '_link')
                for rl in search_by_template(t_link) or []:
                    v = read_number(rl.get('_link'))
                    if v is not None:
                        fact_val = v
                        break
                if fact_val is not None:
                    break
            if fact_val is not None:
                break
        if fact_val is None:
            continue
        indicator = find_indicator(fact)
        if not indicator:
            continue
        max_val = find_norm_value(indicator, KN['nrel_max_value'], KN)
        min_val = find_norm_value(indicator, KN['nrel_min_value'], KN)
        ind_name = get_russian_name(indicator, KN) or f"узел {indicator}"
        if max_val is None and min_val is None:
            log.warning(f"Нормы не найдены для {ind_name}")
            continue

        if max_val is not None and fact_val > max_val:
            verdict_class = KN['concept_violated_periodicity']
            verdict_name = "НАРУШЕНА"
        elif min_val is not None and fact_val < min_val:
            verdict_class = KN['concept_decreased_parameter_value']
            verdict_name = "ПОНИЖЕНО"
        else:
            verdict_class = KN['concept_norm_ok']
            verdict_name = "НОРМА"

        fact_str = f"{fact_val}"
        norm_parts = []
        if min_val is not None:
            norm_parts.append(f">= {min_val}")
        if max_val is not None:
            norm_parts.append(f"<= {max_val}")
        norm_str = " и ".join(norm_parts) if norm_parts else "—"

        line = f"«{ind_name}»: факт {fact_str}, норма {norm_str} -> {verdict_name}"
        log.info(line)
        out_struct = build_result_structure(fact, indicator, ind_name, verdict_class, sensor, KN, line)
        created.append((out_struct, verdict_class))
    return created


def launch_parameter_deviation_agent(input_structure, KN):
    if KN.get('action_parameter_deviation') is None:
        return None
    try:
        action, ok = execute_agent(
            arguments={input_structure: False},
            concepts=[CommonIdentifiers.ACTION, 'action_parameter_deviation'],
            wait_time=5,
        )
        if not ok:
            log.warning("Агент рекомендаций (периодичность): нет рекомендаций")
            return None
        log.info("Агент рекомендаций (периодичность): рекомендация найдена!")
        return action
    except Exception as e:
        log.error(f"Ошибка вызова агента рекомендаций: {e}")
        return None


class PeriodicityCheckAgent(ScAgentClassic):
    def __init__(self) -> None:
        super().__init__("action_check_periodicity")

    def on_event(self, event_element: ScAddr, event_connector: ScAddr, action_element: ScAddr) -> ScResult:
        try:
            KN = resolve_kn()
            sensor_classes = resolve_keynodes({'idtf': 'concept_periodicity_sensor', 'type': sc_type.CONST_NODE_CLASS})
            if not sensor_classes:
                log.error("Класс 'concept_periodicity_sensor' не найден в базе!")
                finish_action_with_status(action_element, False)
                return ScResult.ERROR
            sensor_class = sensor_classes[0]
            sensors = set()
            for arc_type in ARC_ALL:
                t = ScTemplate()
                t.triple(sensor_class >> '_cls', arc_type >> '_a', sc_type.VAR_NODE >> '_sensor')
                for r in search_by_template(t) or []:
                    sensors.add(r.get('_sensor'))
                t2 = ScTemplate()
                t2.triple(sc_type.VAR_NODE >> '_sensor', arc_type >> '_a', sensor_class >> '_cls')
                for r in search_by_template(t2) or []:
                    sensors.add(r.get('_sensor'))
            if not sensors:
                finish_action_with_status(action_element, False)
                return ScResult.ERROR

            all_created = []
            for sensor in sensors:
                for out_struct, verdict_class in process_sensor(sensor, KN):
                    all_created.append(out_struct)
                    if verdict_class in (KN['concept_violated_periodicity'], KN['concept_decreased_parameter_value']):
                        dev_action = launch_parameter_deviation_agent(out_struct, KN)
                        if dev_action:
                            all_created.append(dev_action)

            if all_created:
                generate_action_result(action_element, *all_created)
            ok = len(all_created) > 0
            finish_action_with_status(action_element, ok)
            return ScResult.OK if ok else ScResult.ERROR
        except Exception:
            log.exception("Ошибка в PeriodicityCheckAgent")
            finish_action_with_status(action_element, False)
            return ScResult.ERROR
