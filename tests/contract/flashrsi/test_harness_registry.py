from .fixtures import NativeContract


class NativeHarnessTests(NativeContract):
    def test_miniagent_is_native_and_the_environment_binding_is_reused(self):
        from flashrsi.agents.miniagent import MiniAgent

        actor = self.miniagent()
        self.assertIs(type(actor), MiniAgent)

        async def environment(*args):
            raise AssertionError('Constructor test never executes tasks')

        self.adapter.harnesses.bind_environment(actor, environment)
        self.assertIs(actor._env_runner, environment)
