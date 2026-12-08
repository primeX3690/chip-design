module ds1n12 (input wire [7:0] a, input wire [7:0] b, input wire [7:0] c, input wire [3:0] op, output reg [7:0] r);
    always @* begin
        case (op)
            4'd0: r = a << b[3:0];
            4'd1: r = a | b;
            4'd2: r = a >> b[3:0];
            4'd3: r = (a & b) | (~a & c);
            4'd4: r = b - a;
            default: r = 8'b0;
        endcase
    end
endmodule
