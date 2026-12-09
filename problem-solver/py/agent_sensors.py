import logging
from sc_client.client import search_by_template, generate_elements, get_link_content, resolve_keynodes, get_elements_types
from sc_client.constants import sc_type
from sc_client.models import ScAddr, ScTemplate, ScConstruction, ScLinkContent, ScLinkContentType
from sc_kpm import ScAgentClassic, ScResult
from sc_kpm.utils.action_utils import execute_agent, CommonIdentifiers, finish_action_with_status, generate_action_result, get_action_arguments

log = logging.getLogger("agent2")
ARC = (sc_type.VAR_PERM_POS_ARC, sc_type.VAR_COMMON_ARC, sc_type.VAR_COMMON_EDGE)
def kn():
    return {k: (resolve_keynodes({'idtf': k, 'type': t}) or [None])[0] for k, t in [
        ('nrel_max_value', sc_type.CONST_NODE_NON_ROLE), ('nrel_min_value', sc_type.CONST_NODE_NON_ROLE),
        ('nrel_sensor_reading', sc_type.CONST_NODE_NON_ROLE), ('concept_norm_ok', sc_type.CONST_NODE_CLASS),
        ('concept_increased_parameter_value', sc_type.CONST_NODE_CLASS), ('concept_decreased_parameter_value', sc_type.CONST_NODE_CLASS),
        ('nrel_fact_measurement', sc_type.CONST_NODE_NON_ROLE), ('nrel_main_idtf', sc_type.CONST_NODE_NON_ROLE),
        ('lang_ru', sc_type.CONST_NODE_CLASS), ('nrel_measure', sc_type.CONST_NODE_NON_ROLE),
        ('action_parameter_deviation', sc_type.CONST_NODE_CLASS)]}

def ru(n, K):
    if not n: return ""
    t = ScTemplate(); t.triple(n, sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE_LINK >> '_l')
    for r in search_by_template(t) or []:
        l = r.get('_l'); t2 = ScTemplate(); t2.triple(K['lang_ru'], sc_type.VAR_PERM_POS_ARC, l)
        if search_by_template(t2):
            s = str(get_link_content(l)[0].data).strip('"')
            if s and s not in {'м', 'мм', 'см', 'кг', 'г', '°C', 'C', '%', 'с', 'мин'} and not s.replace('.', '').isdigit(): return s
    return str(n)
def num(a):
    try:
        ts = get_elements_types(a)
        return float(str(get_link_content(a)[0].data).strip().strip('"').strip("'").replace(',', '.')) if ts and ts[0].is_link() else None
    except Exception: return None

def units_of(n, K):
    out = []
    for a1 in ARC:
        for a2 in ARC:
            for fn in (lambda t: t.quintuple(n, a1 >> '_a', sc_type.UNKNOWN >> '_u', a2, K['nrel_measure']),
                       lambda t: t.quintuple(sc_type.UNKNOWN >> '_u', a1 >> '_a', n, a2, K['nrel_measure'])):
                t = ScTemplate(); fn(t)
                out += [(r.get('_u'), r.get('_a')) for r in (search_by_template(t) or [])]
    return out
def get_unit(vn, fact, ind, m_rel, K):
    meas = (resolve_keynodes({"idtf": "measurement_of_fixed_measure", "type": sc_type.CONST_NODE_CLASS}) or [None])[0]
    tm = ScTemplate()
    tm.triple(sc_type.VAR_NODE >> "_m", sc_type.VAR_COMMON_ARC >> "_e", sc_type.VAR_NODE >> "_u")
    tm.triple(K["nrel_measure"], sc_type.VAR_PERM_POS_ARC, "_e")
    edges = [(r.get("_e"), r.get("_u")) for r in (search_by_template(tm) or []) if r.get("_u") != meas]

    ts = ScTemplate(); ts.triple(ind, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE_CLASS >> "_m")
    for c in [r.get("_m") for r in (search_by_template(ts) or [])] + [ind]:
        to = ScTemplate(); to.triple(c, sc_type.UNKNOWN >> "_av", sc_type.UNKNOWN)
        for r in search_by_template(to) or []:
            tst = ScTemplate(); tst.triple(sc_type.VAR_NODE_STRUCTURE >> "_st", sc_type.VAR_PERM_POS_ARC, r.get("_av"))
            for rs in search_by_template(tst) or []:
                st = rs.get("_st")
                for e, u in edges:
                    ti = ScTemplate(); ti.triple(st, sc_type.VAR_PERM_POS_ARC, e)
                    if search_by_template(ti) and (nm := ru(u, K)) and not nm.startswith("ScAddr"):
                        return nm
    return ""

def norm(ind, rel, K):
    if not rel: return None
    ts = ScTemplate(); ts.triple(ind, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE_CLASS >> '_m')
    vals = []
    for c in [r.get('_m') for r in (search_by_template(ts) or [])] + [ind]:
        to = ScTemplate(); to.triple(c, sc_type.UNKNOWN >> '_av', sc_type.UNKNOWN >> '_t')
        for r in search_by_template(to) or []:
            tr = ScTemplate(); tr.triple(rel, sc_type.UNKNOWN, r.get('_av'))
            if not search_by_template(tr): continue
            tgt = r.get('_t'); v = num(tgt)
            if v is not None: vals.append(v); continue
            ti = ScTemplate(); ti.triple(tgt, sc_type.UNKNOWN, sc_type.VAR_NODE_LINK >> '_l')
            vals += [v for ri in (search_by_template(ti) or []) if (v := num(ri.get('_l'))) is not None]
    return (min(vals) if rel == K['nrel_max_value'] else max(vals)) if vals else None
def build(fact, ind, nm, verd, s, K):
    c = ScConstruction(); c.generate_node(sc_type.CONST_NODE_STRUCTURE, 'o')
    c.generate_link(sc_type.CONST_NODE_LINK, ScLinkContent(f'результат проверки для показателя: "{nm}"', ScLinkContentType.STRING), 'nl')
    c.generate_connector(sc_type.CONST_COMMON_ARC, 'o', 'nl', 'ia'); c.generate_connector(sc_type.CONST_PERM_POS_ARC, K['nrel_main_idtf'], 'ia'); c.generate_connector(sc_type.CONST_PERM_POS_ARC, K['lang_ru'], 'nl')
    nodes, arcs = {fact, ind}, set()
    for at in (sc_type.VAR_PERM_POS_ARC, sc_type.VAR_COMMON_ARC):
        for fn in (lambda t: t.triple(fact, at >> '_a', sc_type.UNKNOWN >> '_x'), lambda t: t.triple(sc_type.UNKNOWN >> '_x', at >> '_a', fact)):
            t = ScTemplate(); fn(t)
            for r in search_by_template(t) or []:
                x = r.get('_x'); ts = get_elements_types(x) if x else [];
                if x != s and not (ts and ts[0].is_structure()): nodes.add(x); arcs.add(r.get('_a'))
    ti = ScTemplate(); ti.triple(ind, sc_type.VAR_PERM_POS_ARC >> '_a', sc_type.VAR_NODE_CLASS >> '_s')
    for r in search_by_template(ti) or []:
        if r.get('_s') in nodes: arcs.add(r.get('_a'))
    for n in nodes: c.generate_connector(sc_type.CONST_PERM_POS_ARC, 'o', n)
    for a in arcs: c.generate_connector(sc_type.CONST_PERM_POS_ARC, 'o', a)
    c.generate_connector(sc_type.CONST_PERM_POS_ARC, verd, 'o')
    return generate_elements(c)[0]
class SensorValidationAgent(ScAgentClassic):
    def __init__(self): super().__init__("action_validate_sensors")
    def on_event(self, ev, ec, act):
        try:
            K = kn(); cls = (resolve_keynodes({'idtf': 'concept_sensor', 'type': sc_type.CONST_NODE_CLASS}) or [None])[0]
            sensors = set()
            for at in ARC:
                for fn in (lambda t: t.triple(cls, at, sc_type.VAR_NODE >> '_s'), lambda t: t.triple(sc_type.VAR_NODE >> '_s', at, cls)):
                    t = ScTemplate(); fn(t); sensors.update(r.get('_s') for r in (search_by_template(t) or []))
            args = get_action_arguments(act, 1); tgt = args[0] if args and args[0].is_valid() else None; allowed = None
            if tgt:
                tm = ScTemplate(); tm.triple(tgt, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE >> '_m')
                allowed = {r.get('_m') for r in (search_by_template(tm) or [])}; sensors = {s for s in sensors if s in allowed}
            res = []
            for s in sensors:
                tf = ScTemplate(); tf.quintuple(s, sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE >> '_f', sc_type.VAR_PERM_POS_ARC, K['nrel_sensor_reading'])
                for rf in search_by_template(tf) or []:
                    f = rf.get('_f')
                    if allowed is not None and f not in allowed: continue
                    td = ScTemplate(); td.quintuple(f, sc_type.VAR_COMMON_ARC, sc_type.VAR_NODE >> '_vn', sc_type.VAR_PERM_POS_ARC, K['nrel_fact_measurement'] >> '_mr')
                    val, vn, mr = None, None, None
                    for rd in search_by_template(td) or []:
                        vn, mr = rd.get('_vn'), rd.get('_mr')
                        for at in ARC:
                            tl = ScTemplate(); tl.triple(vn, at, sc_type.VAR_NODE_LINK >> '_l')
                            for rl in search_by_template(tl) or []:
                                if (v := num(rl.get('_l'))) is not None: val = v; break
                            if val is not None: break
                    if val is None: continue
                    ind = None
                    for fn in (lambda t: t.triple(f, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE_SUPERCLASS >> '_i'), lambda t: t.triple(sc_type.VAR_NODE_SUPERCLASS >> '_i', sc_type.VAR_PERM_POS_ARC, f)):
                        ti = ScTemplate(); fn(ti); ri = search_by_template(ti)
                        if ri: ind = ri[0].get('_i'); break
                    if not ind: continue
                    mx, mn = norm(ind, K['nrel_max_value'], K), norm(ind, K['nrel_min_value'], K)
                    if mx is None and mn is None: continue
                    verd = K['concept_increased_parameter_value'] if (mx is not None and val > mx) else (K['concept_decreased_parameter_value'] if (mn is not None and val < mn) else K['concept_norm_ok'])
                    u = get_unit(vn, f, ind, mr, K); suf = f" {u}" if u else ""; nm = ru(ind, K)
                    log.info(f"Датчик: {ru(s, K)} | Показатель: {nm}")
                    log.info(f"Факт: {val}{suf} | Max: {f'{mx}{suf}' if mx is not None else 'None'} | Min: {f'{mn}{suf}' if mn is not None else 'None'} | Вердикт: {ru(verd, K)}")
                    st = build(f, ind, nm, verd, s, K); res.append(st)
                    if verd != K['concept_norm_ok']:
                        da, ok = execute_agent({st: False}, [CommonIdentifiers.ACTION, 'action_parameter_deviation'], wait_time=5)
                        if ok and da: log.info("Агент поиска рекомендаций: рекомендация найдена!"); res.append(da)
            if res: generate_action_result(act, *res)
            finish_action_with_status(act, True); return ScResult.OK
        except Exception:
            log.exception("Ошибка"); finish_action_with_status(act, False); return ScResult.ERROR
