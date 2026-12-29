"""Resources and the prompt: the layer for hosts that attach context themselves."""

import json

import yaml
from fastmcp import Client, FastMCP
from semantido import SemanticLayer
from semantido.exporters import to_markdown

from tests.conftest import TABLES
from tests.helpers import call, read

DOCUMENTS = {
    "semantido://layer": "text/markdown",
    "semantido://layer.json": "application/json",
    "semantido://concepts": "text/markdown",
    "semantido://ossie.yaml": "application/yaml",
    "semantido://lint": "text/markdown",
}


async def test_lists_the_layer_documents_and_one_page_per_table(server: FastMCP) -> None:
    async with Client(server) as client:
        listed = {str(resource.uri): resource for resource in await client.list_resources()}

    pages = {f"semantido://tables/{table}": "text/markdown" for table in TABLES}
    assert {uri: resource.mime_type for uri, resource in listed.items()} == {**DOCUMENTS, **pages}
    assert listed["semantido://tables/trades"].title == "Table trades"
    assert all(resource.description for resource in listed.values())


async def test_layer_documents_are_semantidos_own_exports(
    server: FastMCP, layer: SemanticLayer
) -> None:
    assert await read(server, "semantido://layer") == to_markdown(layer)
    assert set(json.loads(await read(server, "semantido://layer.json"))["tables"]) == TABLES
    assert "Notional" in await read(server, "semantido://concepts")
    ossie = yaml.safe_load(await read(server, "semantido://ossie.yaml"))
    assert ossie["name"] == "markets"  # named after the models module
    assert "No findings" in await read(server, "semantido://lint")


async def test_table_page_is_what_describe_table_returns(server: FastMCP) -> None:
    page = await read(server, "semantido://tables/trades")
    described = (await call(server, "describe_table", table="trades")).content[0].text
    assert page == described


async def test_prompt_carries_the_workflow_and_the_question(server: FastMCP) -> None:
    async with Client(server) as client:
        prompts = {prompt.name: prompt for prompt in await client.list_prompts()}
        result = await client.get_prompt("answer_data_question", {"question": "How many trades?"})

    arguments = prompts["answer_data_question"].arguments
    assert [(argument.name, argument.required) for argument in arguments] == [("question", True)]
    text = result.messages[0].content.text
    assert "describe_table for every table" in text
    assert text.endswith("Question: How many trades?")
