module ds1n30 (input wire [11:0] a, input wire [11:0] b, input wire [11:0] c, input wire [3:0] op, output reg [11:0] r);
    always @* begin
        case (op)
            4'd0: r = a << b[3:0];
            4'd1: r = a >> b[3:0];
            4'd2: r = {11'b0, (a == b)};
            4'd3: r = a ^ b ^ c;
            4'd4: r = (a & b) | (~a & c);
            4'd5: r = a - b;
            4'd6: r = a + b;
            4'd7: r = {11'b0, (a < b)};
            4'd8: r = a ^ b;
            default: r = 12'b0;
        endcase
    end
endmodule
