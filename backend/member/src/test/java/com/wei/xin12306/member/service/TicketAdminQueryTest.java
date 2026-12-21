package com.wei.xin12306.member.service;

import com.github.pagehelper.PageHelper;
import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.MemberLoginResp;
import com.wei.xin12306.member.domain.TicketExample;
import com.wei.xin12306.member.mapper.TicketMapper;
import com.wei.xin12306.member.req.TicketQueryReq;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.test.util.ReflectionTestUtils;
import java.util.List;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

/** 管理列表和会员自己的车票列表分别使用各自的查询范围。 */
class TicketAdminQueryTest {
    @AfterEach
    void clearThreadState() {
        PageHelper.clearPage();
        LoginMemberContext.remove();
    }

    @Test
    void anonymousAdminCanListTicketsWithoutAMemberContext() {
        var mapper = mock(TicketMapper.class);
        var service = new TicketService();
        ReflectionTestUtils.setField(service, "ticketMapper", mapper);
        when(mapper.selectByExample(any())).thenReturn(List.of());
        var request = new TicketQueryReq();
        request.setPage(1);
        request.setSize(10);
        assertEquals(0, service.queryAdminList(request).getTotal());
        var query = ArgumentCaptor.forClass(TicketExample.class);
        verify(mapper).selectByExample(query.capture());
        assertTrue(query.getValue().getOredCriteria().isEmpty());
    }

    @Test
    void ordinaryTicketQueryRemainsBoundToTheLoggedInMember() {
        var mapper = mock(TicketMapper.class);
        var service = new TicketService();
        ReflectionTestUtils.setField(service, "ticketMapper", mapper);
        when(mapper.selectByExample(any())).thenReturn(List.of());
        var member = new MemberLoginResp();
        member.setId(123L);
        LoginMemberContext.setMember(member);
        var request = new TicketQueryReq();
        request.setPage(1);
        request.setSize(10);
        request.setMemberId(999L);
        service.queryList(request);
        var query = ArgumentCaptor.forClass(TicketExample.class);
        verify(mapper).selectByExample(query.capture());
        var criteria = query.getValue().getOredCriteria().get(0).getAllCriteria();
        assertEquals(1, criteria.size());
        assertEquals(123L, criteria.get(0).getValue());
    }
}
