# SPDX-License-Identifier: Apache-2.0
"""Which agent a model call is credited to. No TradingAgents install needed."""
import os, sys, unittest
from tests.fixtures import ROOT

sys.path.insert(0, os.path.join(ROOT, "tools"))
import ta_runner as R

who = lambda **meta: R._Usage._agent_from({"metadata": meta})


class Agent(unittest.TestCase):
    def test_analyst_inside_a_subgraph_keeps_its_name(self):
        self.assertEqual(who(langgraph_node="agent",
                             langgraph_checkpoint_ns="Market Analyst:1a|agent:2b"), "Market Analyst")

    def test_plain_node(self):
        self.assertEqual(who(langgraph_node="Trader", langgraph_checkpoint_ns="Trader:1a"), "Trader")
        self.assertEqual(who(langgraph_node="Trader"), "Trader")
        self.assertEqual(who(langgraph_node="Trader", langgraph_checkpoint_ns=""), "Trader")

    def test_unknown(self):
        self.assertEqual(who(), "unattributed")


if __name__ == "__main__":
    unittest.main()
