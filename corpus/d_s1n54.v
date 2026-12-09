module ds1n54 (input wire [11:0] a, input wire [11:0] b, input wire [11:0] c, input wire [3:0] op, output reg [11:0] r);
    always @* begin
        case (op)
            4'd0: r = ~a;
            4'd1: r = a | b;
            4'd2: r = a + b + c;
            4'd3: r = (a & b) | (~a & c);
            4'd4: r = a ^ b ^ c;
            4'd5: r = a + b;
            default: r = 12'b0;
        endcase
    end
endmodule
