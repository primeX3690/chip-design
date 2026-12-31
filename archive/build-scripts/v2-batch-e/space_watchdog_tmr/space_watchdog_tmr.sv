module space_watchdog_tmr #(
    parameter integer COUNTER_BITS = 8,
    parameter integer TIMEOUT_CYCLES = 64,
    parameter integer REDUNDANCY = 3
) (
    input wire clk, rst, kick, enable,
    output wire expired,
    output wire disagreement,
    output wire [COUNTER_BITS-1:0] elapsed
);
    localparam [COUNTER_BITS-1:0] LIMIT = TIMEOUT_CYCLES;
    (* keep = 1, DONT_TOUCH = 1, NO_RETIME = 1 *) reg [COUNTER_BITS-1:0] lane_a;
    (* keep = 1, DONT_TOUCH = 1, NO_RETIME = 1 *) reg [COUNTER_BITS-1:0] lane_b;
    (* keep = 1, DONT_TOUCH = 1, NO_RETIME = 1 *) reg [COUNTER_BITS-1:0] lane_c;
    wire [COUNTER_BITS-1:0] decoded_b = ~lane_b;
    wire [COUNTER_BITS-1:0] decoded_c = lane_c ^ {COUNTER_BITS{1'b1}} >> 1;

    assign elapsed = REDUNDANCY == 1 ? lane_a :
        (lane_a & decoded_b) | (lane_a & decoded_c) | (decoded_b & decoded_c);
    assign expired = elapsed >= LIMIT;
    assign disagreement = REDUNDANCY == 3 && (lane_a != decoded_b || lane_a != decoded_c);

    function automatic [COUNTER_BITS-1:0] update;
        input [COUNTER_BITS-1:0] count;
        begin
            if (rst || kick) update = 0;
            else if (enable && count < LIMIT) update = count + 1'b1;
            else update = count;
        end
    endfunction

    always @(posedge clk) begin
        lane_a <= update(lane_a);
        lane_b <= ~update(decoded_b);
        lane_c <= update(decoded_c) ^ ({COUNTER_BITS{1'b1}} >> 1);
    end
endmodule
