from tests.infrastructure.matrix_sas_fixture import SasExchangeFixture


class SasExchangeTests(SasExchangeFixture):
    async def test_persists_when_peer_mac_follows_local_confirmation(self) -> None:
        """Given real start/accept/keys; When local confirms before MAC; Then dual trust reopens."""
        await self.exchange()
        self.assert_untrusted()

        await self.confirm()
        self.assert_untrusted()
        await self.receive(self.remote_mac())

        self.assertTrue(self.sas.verified)
        self.assertTrue(self.remote.verified)
        self.assert_reopened()

    async def test_persists_when_local_confirmation_follows_peer_mac(self) -> None:
        """Given real start/accept/keys; When peer MAC precedes confirm; Then trust reopens."""
        await self.exchange()
        await self.receive(self.remote_mac())
        self.assert_untrusted()

        await self.confirm()

        self.assertTrue(self.sas.verified)
        self.assertTrue(self.remote.verified)
        self.assert_reopened()
