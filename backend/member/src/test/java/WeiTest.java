import com.wei.xin12306.member.entity.Member;
import com.wei.xin12306.member.service.MemberService;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;

import java.util.Arrays;
import java.util.List;
import java.util.stream.Collectors;

/**
 * @author wjx
 * @ClassName WeiTest
 * @description:
 * @date 2024-05-11 15:32
 * @version: 1.0
 */
@SpringBootTest
public class WeiTest {
    @Autowired
    private MemberService memberService;

    @Test
    public void test1() {
        for (int i = 0; i < 100; i++) {
            Member member = new Member();
            member.setMobile(i + "");
            memberService.save(member);
        }
        long count = memberService.count();
        System.out.println(count);
        List<Member> list = memberService.list();
        list.forEach(System.out::println);
        list.forEach(member -> {
            member.setMobile(member.getMobile() + "");
            memberService.updateById(member);
        });
        list = memberService.list();
        list.forEach(System.out::println);
        list.forEach(e -> {
            memberService.removeById(e.getId());
        });
    }
}
