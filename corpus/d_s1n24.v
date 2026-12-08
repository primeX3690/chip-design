module ds1n24 (input wire [15:0] a, input wire [15:0] b, input wire [15:0] c, input wire [3:0] op, output reg [15:0] r);
    always @* begin
        case (op)
            4'd0: r = a - b;
            4'd1: r = {15'b0, (a == b)};
            4'd2: r = a + b + c;
            4'd3: r = a ^ b;
            4'd4: r = {15'b0, (a < b)};
            4'd5: r = (a & b) | (~a & c);
            4'd6: r = a << b[3:0];
            4'd7: r = a + b;
            default: r = 16'b0;
        endcase
    end
endmodule
