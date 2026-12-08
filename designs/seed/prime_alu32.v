// prime_alu32.v -- original 32-bit integer ALU written from scratch for PRIME / EvoHDL.
// No third-party RTL. op encoding:
//   0 ADD  1 SUB  2 AND  3 OR  4 XOR  5 SLT  6 SLTU  7 SLL  8 SRL  9 SRA  10 NOR  11 PASS_B
module prime_alu32 (
    input  [31:0] a,
    input  [31:0] b,
    input  [3:0]  op,
    output [31:0] result,
    output        zero,
    output        carry,
    output        overflow
);
    wire        sub   = (op == 4'd1) | (op == 4'd5) | (op == 4'd6);
    wire [31:0] bx    = b ^ {32{sub}};
    wire [32:0] sum   = {1'b0, a} + {1'b0, bx} + {32'b0, sub};
    wire        slt   = (a[31] ^ b[31]) ? a[31] : sum[31];
    wire        sltu  = ~sum[32];
    wire [4:0]  sh    = b[4:0];
    wire [31:0] sll   = a << sh;
    wire [31:0] srl   = a >> sh;
    wire [31:0] sra   = (a >> sh) | ({32{a[31]}} << (6'd32 - {1'b0, sh}));
    reg  [31:0] r;
    always @(*) begin
        case (op)
            4'd0:    r = sum[31:0];
            4'd1:    r = sum[31:0];
            4'd2:    r = a & b;
            4'd3:    r = a | b;
            4'd4:    r = a ^ b;
            4'd5:    r = {31'b0, slt};
            4'd6:    r = {31'b0, sltu};
            4'd7:    r = sll;
            4'd8:    r = srl;
            4'd9:    r = (sh == 5'd0) ? a : sra;
            4'd10:   r = ~(a | b);
            4'd11:   r = b;
            default: r = 32'b0;
        endcase
    end
    assign result   = r;
    assign zero     = (r == 32'b0);
    assign carry    = sum[32] & ((op == 4'd0) | (op == 4'd1));
    assign overflow = ((op == 4'd0) & (a[31] == b[31]) & (sum[31] != a[31])) |
                      ((op == 4'd1) & (a[31] != b[31]) & (sum[31] != a[31]));
endmodule
