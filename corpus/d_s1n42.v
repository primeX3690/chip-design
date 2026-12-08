module ds1n42 (input wire [7:0] a, input wire [7:0] b, input wire [7:0] c, input wire [3:0] op, output reg [7:0] r);
    always @* begin
        case (op)
            4'd0: r = ~a;
            4'd1: r = a - b;
            4'd2: r = b - a;
            4'd3: r = {7'b0, (a < b)};
            4'd4: r = a ^ b;
            4'd5: r = a & b;
            4'd6: r = a >> b[3:0];
            4'd7: r = a | b;
            default: r = 8'b0;
        endcase
    end
endmodule
