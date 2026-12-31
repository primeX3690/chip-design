module tb;
    reg clk=0, rst=1, kick=0, enable=0;
    wire expired, disagreement;
    wire [8-1:0] elapsed;
    space_watchdog_tmr dut(clk,rst,kick,enable,expired,disagreement,elapsed);
    always #5 clk=!clk;
    initial begin
        repeat (2) @(negedge clk);
        rst=0;
        if (0 > 0) begin
            force dut.lane_a=0;
            force dut.lane_b=~0;
            force dut.lane_c=0 ^ ({8{1'b1}} >> 1);
            #1;
            release dut.lane_a; release dut.lane_b; release dut.lane_c;
        end
        enable=1;
        repeat (64) @(negedge clk);
        if (!expired || disagreement || elapsed != 64) $fatal(1,"timeout");
        repeat (2) @(negedge clk);
        if (elapsed != 64) $fatal(1,"wrap");
        enable=0; kick=1;
        @(negedge clk); kick=0;
        if (expired || elapsed != 0) $fatal(1,"kick");
        if (3 == 3) begin
            force dut.lane_a='1;
            #1;
            if (!disagreement || elapsed != 0 || expired) $fatal(1,"majority vote");
            release dut.lane_a;
        end
        $display("IP_TEST_PASS"); $finish;
    end
endmodule
