"""Self-contained subgraphs, one package each with its own `state.py` and `graph.py`.

Add one to the outer graph with `builder.add_node("research", research_graph)` when it shares
state keys with `State`, or call it from a node (as `nodes/act.py` does with the executor) when
you want to control exactly what goes in and comes out.
"""
