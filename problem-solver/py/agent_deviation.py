import logging
from collections import deque

from sc_client.client import (
    get_elements_types,
    get_link_content,
    search_by_template,
)
from sc_client.constants import sc_type
from sc_client.models import ScAddr, ScTemplate

from sc_kpm import (
    ScAgentClassic,
    ScKeynodes,
    ScModule,
    ScResult,
    ScServer,
)
from sc_kpm.utils.action_utils import (
    finish_action_with_status,
    generate_action_result,
    get_action_arguments,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="[%d-%b-%y %H:%M:%S]",
)

SC_SERVER_URL = "ws://localhost:8090/ws_json"
ACTION_CLASS_IDTF = "action_parameter_deviation"


class ParameterDeviationAgent(ScAgentClassic):
    DEVIATION_CLASSES = (
        "concept_increased_parameter_value",
        "concept_decreased_parameter_value",
        "concept_violated_periodicity",
    )

    def __init__(self) -> None:
        super().__init__(ACTION_CLASS_IDTF)

    @staticmethod
    def resolve_keynode(identifier: str) -> ScAddr:
        keynode = ScKeynodes.resolve(identifier, None)

        if keynode is None or not keynode.is_valid():
            raise ValueError(f"Keynode '{identifier}' was not found")

        return keynode

    def get_ru_idtf(self, node: ScAddr) -> str:
        try:
            nrel_main_idtf = self.resolve_keynode("nrel_main_idtf")
            lang_ru = self.resolve_keynode("lang_ru")

            template = ScTemplate()
            template.quintuple(
                node,
                sc_type.VAR_COMMON_ARC,
                sc_type.VAR_NODE_LINK >> "_link",
                sc_type.VAR_PERM_POS_ARC,
                nrel_main_idtf,
            )
            template.triple(
                lang_ru,
                sc_type.VAR_PERM_POS_ARC,
                "_link",
            )

            results = search_by_template(template) or []
            if results:
                link = results[0].get("_link")
                contents = get_link_content(link)

                if contents:
                    return str(contents[0].data).strip('"')

        except Exception as error:
            self.logger.debug(
                "Не удалось получить название элемента %s: %s",
                node,
                error,
            )

        return str(node)

    def on_event(
        self,
        event_element: ScAddr,
        event_connector: ScAddr,
        action_element: ScAddr,
    ) -> ScResult:
        del event_element, event_connector

        try:
            result = self.run(action_element)
            finish_action_with_status(
                action_element,
                result == ScResult.OK,
            )
            return result

        except Exception:
            self.logger.exception("Ошибка обработки действия агента")
            finish_action_with_status(action_element, False)
            return ScResult.ERROR

    def run(self, action_node: ScAddr) -> ScResult:

        try:
            input_arguments = get_action_arguments(action_node, 1)

            if not input_arguments or not input_arguments[0]:
                self.logger.error("Входная структура не найдена")
                return ScResult.ERROR_INVALID_PARAMS

            input_structure = input_arguments[0]

            deviation_class = self.find_deviation_class(input_structure)
            if deviation_class is None:
                self.logger.error("Класс отклонения не найден")
                return ScResult.ERROR_INVALID_PARAMS


            parameter_superclass = self.find_parameter_superclass(
                input_structure
            )
            if parameter_superclass is None:
                self.logger.error("Суперкласс параметра не найден")
                return ScResult.ERROR_INVALID_PARAMS


            parameter = self.find_parameter(
                input_structure,
                parameter_superclass,
            )
            if parameter is None:
                self.logger.error("Конкретный параметр не найден")
                return ScResult.ERROR_INVALID_PARAMS


            candidate_structures = self.find_structures_containing(
                deviation_class
            )
            if not candidate_structures:
                self.logger.error(
                    "В базе знаний не найдены структуры с классом отклонения"
                )
                return ScResult.ERROR_INVALID_PARAMS


            for candidate in candidate_structures:
                premise = self.find_matching_premise(
                    candidate,
                    deviation_class,
                    parameter_superclass,
                )
                if premise is None:
                    continue


                conclusion = self.find_conclusion(premise)
                if conclusion is None:
                    continue

                generate_action_result(action_node, conclusion)
                self.logger.info("Рекомендация найдена!")
                return ScResult.OK

            self.logger.warning("Подходящее правило не найдено")
            return ScResult.ERROR_INVALID_PARAMS

        except Exception:
            self.logger.exception("Ошибка при поиске рекомендаций")
            return ScResult.ERROR_INVALID_PARAMS

    @staticmethod
    def get_structure_members(structure: ScAddr) -> list[ScAddr]:
        template = ScTemplate()
        template.triple(
            structure,
            sc_type.VAR_PERM_POS_ARC,
            sc_type.VAR_NODE,
        )

        return [
            result.get(2)
            for result in (search_by_template(template) or [])
        ]

    def iter_nested_structures(self, root_structure: ScAddr):
        queue = deque([root_structure])
        visited = set()

        while queue:
            current = queue.popleft()

            if current in visited:
                continue

            visited.add(current)
            yield current

            members = self.get_structure_members(current)
            if not members:
                continue

            member_types = get_elements_types(*members)

            for member, member_type in zip(members, member_types):
                if member_type.is_structure() and member not in visited:
                    queue.append(member)

    def structure_contains(
        self,
        structure: ScAddr,
        element: ScAddr,
    ) -> bool:
        for current_structure in self.iter_nested_structures(structure):
            for source, target in (
                (current_structure, element),
                (element, current_structure),
            ):
                template = ScTemplate()
                template.triple(
                    source,
                    sc_type.VAR_PERM_POS_ARC,
                    target,
                )

                if search_by_template(template):
                    return True

        return False


    def find_deviation_class(
        self,
        input_structure: ScAddr,
    ) -> ScAddr | None:
        for identifier in self.DEVIATION_CLASSES:
            class_node = self.resolve_keynode(identifier)

            if self.structure_contains(input_structure, class_node):
                return class_node

        return None

    def find_parameter_superclass(
        self,
        input_structure: ScAddr,
    ) -> ScAddr | None:
        found = []

        for current_structure in self.iter_nested_structures(input_structure):
            template = ScTemplate()
            template.triple(
                current_structure,
                sc_type.VAR_PERM_POS_ARC,
                sc_type.VAR_NODE_SUPERCLASS,
            )

            for result in search_by_template(template) or []:
                superclass = result.get(2)
                if superclass is not None and superclass not in found:
                    found.append(superclass)

        if not found:
            return None

        if len(found) > 1:
            self.logger.warning(
                "Найдено несколько суперклассов параметров: %s. "
                "Используется первый.",
                found,
            )

        return found[0]

    def find_parameter(
        self,
        input_structure: ScAddr,
        parameter_superclass: ScAddr,
    ) -> ScAddr | None:
        template = ScTemplate()
        template.triple(
            parameter_superclass,
            sc_type.VAR_PERM_POS_ARC,
            sc_type.VAR_NODE_CLASS,
        )

        parameters = []

        for result in search_by_template(template) or []:
            parameter = result.get(2)

            if (
                parameter is not None
                and parameter not in parameters
                and self.structure_contains(input_structure, parameter)
            ):
                parameters.append(parameter)

        if not parameters:
            return parameter_superclass

        if len(parameters) > 1:
            self.logger.warning(
                "Для суперкласса %s найдено несколько параметров: %s. "
                "Используется первый.",
                parameter_superclass,
                parameters,
            )

        return parameters[0]

    def find_structures_containing(
        self,
        element: ScAddr,
    ) -> list[ScAddr]:
        template = ScTemplate()
        template.triple(
            sc_type.VAR_NODE,
            sc_type.VAR_PERM_POS_ARC,
            element,
        )

        possible_containers = []

        for result in search_by_template(template) or []:
            container = result.get(0)
            if container is not None and container not in possible_containers:
                possible_containers.append(container)

        if not possible_containers:
            return []

        container_types = get_elements_types(*possible_containers)

        return [
            container
            for container, element_type in zip(
                possible_containers,
                container_types,
            )
            if element_type.is_structure()
        ]

    def find_matching_premise(
        self,
        candidate_structure: ScAddr,
        deviation_class: ScAddr,
        parameter_superclass: ScAddr,
    ) -> ScAddr | None:
        contains_deviation = self.structure_contains(
            candidate_structure,
            deviation_class,
        )
        contains_parameter_superclass = self.structure_contains(
            candidate_structure,
            parameter_superclass,
        )

        if contains_deviation and contains_parameter_superclass:
            return candidate_structure

        return None

    def find_conclusion(self, premise: ScAddr) -> ScAddr | None:
        implication_relation = self.resolve_keynode("nrel_implication")

        # Проверяем исходящую связь:
        # premise -> connector -> conclusion
        outgoing_template = ScTemplate()
        outgoing_template.triple(
            premise,
            sc_type.VAR_CONNECTOR,
            sc_type.VAR_NODE,
        )

        outgoing_results = search_by_template(outgoing_template) or []

        for result in outgoing_results:
            connector = result.get(1)
            target = result.get(2)

            if connector is None or target is None:
                continue

            relation_template = ScTemplate()
            relation_template.triple(
                implication_relation,
                sc_type.VAR_PERM_POS_ARC,
                connector,
            )

            if search_by_template(relation_template):
                return target

        # Проверяем входящую связь:
        # source -> connector -> premise
        incoming_template = ScTemplate()
        incoming_template.triple(
            sc_type.VAR_NODE,
            sc_type.VAR_CONNECTOR,
            premise,
        )

        incoming_results = search_by_template(incoming_template) or []

        for result in incoming_results:
            source = result.get(0)
            connector = result.get(1)

            if source is None or connector is None:
                continue

            relation_template = ScTemplate()
            relation_template.triple(
                implication_relation,
                sc_type.VAR_PERM_POS_ARC,
                connector,
            )

            if search_by_template(relation_template):
                return source

        self.logger.warning(
            "Заключение для посылки %s не найдено",
            premise,
        )
        return None


def main() -> None:
    server = ScServer(SC_SERVER_URL)

    with server.connect():
        agent = ParameterDeviationAgent()
        server.add_modules(ScModule(agent))
        server.register_modules()

        logging.info(
            "ParameterDeviationAgent запущен и ожидает действий..."
        )
        server.serve()


if __name__ == "__main__":
    main()
