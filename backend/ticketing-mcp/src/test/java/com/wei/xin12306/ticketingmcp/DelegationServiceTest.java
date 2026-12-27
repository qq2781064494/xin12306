package com.wei.xin12306.ticketingmcp;

import cn.hutool.crypto.GlobalBouncyCastleProvider;
import cn.hutool.jwt.JWTUtil;
import com.wei.xin12306.ticketingmcp.security.*;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Map;
import java.util.Set;

import static com.wei.xin12306.ticketingmcp.TestFixtures.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class DelegationServiceTest {
    static String memberToken(String member, long expires) {
        GlobalBouncyCastleProvider.setUseBouncyCastle(false);
        return JWTUtil.createToken(Map.of("id", member, "exp", expires, "nbf", Instant.now().minusSeconds(5).getEpochSecond()), JWT_SECRET.getBytes(StandardCharsets.UTF_8));
    }
    @Test void issuedMcpCredentialIsDistinctAndCannotOutliveMemberLogin() {
        var store = mock(DelegationStore.class); var auth = new DelegationService(JWT_SECRET, store);
        String token = memberToken("1", Instant.now().plusSeconds(120).getEpochSecond());
        var issued = auth.issue(token, Set.of("rail:read"), Set.of(), Set.of(), 600);
        assertNotEquals(token, issued.accessToken()); assertTrue(issued.accessToken().startsWith("tmcp_"));
        assertTrue(issued.delegation().expiresAt().isBefore(Instant.now().plusSeconds(121)));
        assertEquals(token, issued.delegation().memberToken()); verify(store).save(issued.accessToken(), issued.delegation());
        assertFalse(issued.toString().contains(token)); assertFalse(issued.delegation().toString().contains(token));
    }
    @Test void everyCallLoadsCurrentGrantAndRevocationTakesEffect() {
        var store = mock(DelegationStore.class); var auth = new DelegationService(JWT_SECRET, store);
        String token = memberToken("1", Instant.now().plusSeconds(600).getEpochSecond());
        var issued = auth.issue(token, Set.of("rail:read"), Set.of(), Set.of(), 300);
        when(store.find(issued.accessToken())).thenReturn(issued.delegation());
        assertEquals("1", auth.authenticate("Bearer " + issued.accessToken()).memberId());
        auth.revoke("Bearer " + issued.accessToken()); verify(store).revoke(issued.accessToken());
        when(store.find(issued.accessToken())).thenReturn(null);
        assertThrows(ToolFailure.class, () -> auth.authenticate("Bearer " + issued.accessToken()));
        // 登录 JWT 不能直接当作 MCP bearer 透传。
        assertThrows(ToolFailure.class, () -> auth.authenticate("Bearer " + token));
    }
    @Test void expiredOrMalformedMemberCredentialsCannotAuthorize() {
        var auth = new DelegationService(JWT_SECRET, mock(DelegationStore.class));
        for (String token : java.util.List.of("not-a-token", memberToken("1", Instant.now().minusSeconds(5).getEpochSecond()),
                memberToken("0", Instant.now().plusSeconds(60).getEpochSecond()))) {
            assertThrows(ToolFailure.class, () -> auth.issue(token, Set.of("rail:read"), Set.of(), Set.of(), 60));
        }
    }
    @Test void cannotGrantWriteScopesOrInjectResourcePaths() {
        var auth = new DelegationService(JWT_SECRET, mock(DelegationStore.class));
        String token = memberToken("1", Instant.now().plusSeconds(600).getEpochSecond());
        assertThrows(ToolFailure.class, () -> auth.issue(token, Set.of("booking:write"), Set.of(), Set.of(), 60));
        assertThrows(ToolFailure.class, () -> auth.issue(token, Set.of("orders:read"), Set.of("../admin"), Set.of(), 60));
        assertThrows(ToolFailure.class, () -> auth.issue(token, Set.of("admission:read"), Set.of(), Set.of("bad"), 60));
    }
    @Test void memberMismatchOrExpiredGrantIsRejectedEvenWithStoredRecord() {
        var store = mock(DelegationStore.class); var auth = new DelegationService(JWT_SECRET, store);
        String bearer = "tmcp_" + "a".repeat(43);
        String token = memberToken("1", Instant.now().plusSeconds(600).getEpochSecond());
        when(store.find(bearer)).thenReturn(new Delegation("id", "2", token, Set.of("rail:read"), Set.of(), Set.of(), Instant.now().plusSeconds(60)));
        assertThrows(ToolFailure.class, () -> auth.authenticate("Bearer " + bearer));
        when(store.find(bearer)).thenReturn(new Delegation("id", "1", token, Set.of("rail:read"), Set.of(), Set.of(), Instant.now().minusSeconds(1)));
        assertThrows(ToolFailure.class, () -> auth.authenticate("Bearer " + bearer));
    }
    @Test void tamperedOrExpiredPersonalReferencesAreRejected() {
        var codec = new ReferenceCodec(properties(true), JSON); var grant = grant("1", Set.of("rail:read"));
        String reference = codec.encode(grant, "order", "991");
        assertThrows(ToolFailure.class, () -> codec.decode(grant, "order", reference + "x"));
        var expired = new Delegation("id", "1", "token", Set.of(), Set.of(), Set.of(), Instant.now().minusSeconds(1));
        assertThrows(ToolFailure.class, () -> codec.decode(grant, "order", codec.encode(expired, "order", "991")));
    }
    @Test void operationsRequireExplicitReadPermissionAndCannotBeInjectedIntoAQueryGrant() {
        var auth = new DelegationService(JWT_SECRET, mock(DelegationStore.class));
        String token = memberToken("1", Instant.now().plusSeconds(600).getEpochSecond());
        for (var ops : java.util.List.of(Set.<String>of(), Set.of("bad-id"), Set.of("F".repeat(32)))) {
            assertThrows(ToolFailure.class, () -> auth.issue(token, BookingToolsTest.BUY, Set.of(), Set.of(), 300, ops));
        }
        for (var scopes : java.util.List.of(Set.of("rail:read"), Set.of("booking:write"), Set.of("booking:cancel"))) {
            assertThrows(ToolFailure.class, () -> auth.issue(token, scopes, Set.of(), Set.of(), 300, Set.of(BookingToolsTest.OP)));
        }
    }
}
