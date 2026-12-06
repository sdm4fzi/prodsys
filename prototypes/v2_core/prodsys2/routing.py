"""What a token needs next: a sequence or a precedence graph.

Part of ``Sim`` (mixin).  Uses from the kernel: ``elig``, ``policy``,
``demand``, ``finish``.
"""

from __future__ import annotations

from .tables import Token


def op_of(node: str) -> str:
    """Node of a graph -> its op ("weld#2" repeats "weld")."""
    return node.split("#")[0]


class Routing:
    def advance(self, token: Token) -> None:
        """Create the demand(s) for what the token needs next."""
        self.tokens[token.id] = token
        if token.graph is not None:
            self.advance_graph(token)
        elif token.i >= len(token.route):
            self.finish(token)
        else:
            options = self.elig[token.route[token.i]]
            if len(options) > 1 and all(o.pull and o.claims for o in options):
                # every row pulls: bind late, the first free pool takes it
                self.demand(token, options[0], alts={o.claims[0][0]: o for o in options})
            else:
                self.demand(token, options[0] if len(options) == 1 else self.policy.route(token, options, self))

    def advance_graph(self, token: Token) -> None:
        """Start what the precedence graph allows: every node whose predecessors are done."""
        graph, done, busy = token.graph, token.done, token.busy
        while len(busy) < token.width:
            ready = [n for n, pre in graph.items()
                     if n not in done and n not in busy and all(p in done for p in pre)]
            if busy:  # in parallel only work that comes to the token
                at_token = lambda n: all(o.site == "token" for o in self.elig[op_of(n)])
                ready = [n for n in ready if at_token(n)] if all(map(at_token, busy)) else []
            if not ready:
                break
            options = [(n, o) for n in ready for o in self.elig[op_of(n)]]
            if len(options) == 1:
                node, opt = options[0]
            else:  # the policy picks the next op together with its resource
                opt = self.policy.route(token, [o for _, o in options], self)
                node = next(n for n, o in options if o is opt)
            busy.add(node)
            self.demand(token, opt, node=node)
        if not busy and len(done) == len(graph):
            self.finish(token)

    def routed(self, token: Token, node, extra: list) -> None:
        """An op is done for the token; ``extra`` ops come next (rework, sub-route)."""
        if token.graph is None:
            token.i += 1
            if extra:
                token.route[token.i:token.i] = extra
            return
        graph = token.graph
        token.busy.discard(node)
        token.done.add(node)
        if extra:  # inserted ops: after this node, before everything that waited for it
            after = [n for n, pre in graph.items() if node in pre]
            last = node
            for op in extra:
                new = op if op not in graph else f"{op}#{len(graph)}"
                graph[new] = (last,)
                last = new
            for n in after:
                graph[n] = tuple(last if p == node else p for p in graph[n])

    def fork_route(self, token: Token, part: Token) -> None:
        """A part of the token goes on alone: it is where the token is in its route."""
        part.i = token.i
        if token.graph is not None:
            part.graph, part.done, part.width = dict(token.graph), set(token.done), token.width
