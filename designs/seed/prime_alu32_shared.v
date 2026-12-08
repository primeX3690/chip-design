// prime_alu32_shared.v (resource-shared shifter: ONE right barrel shifter + bit-reversal muxes for SLL/SRL/SRA)
// prime_alu32.v -- original 32-bit integer ALU written from scratch for PRIME / EvoHDL.
// No third-party RTL. op encoding:
//   0 ADD  1 SUB  2 AND  3 OR  4 XOR  5 SLT  6 SLTU  7 SLL  8 SRL  9 SRA  10 NOR  11 PASS_B
module prime_alu32_shared (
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
    wire        is_left = (op == 4'd7);
    wire        fill    = (op == 4'd9) & a[31];
    wire [31:0] a_rev   = {a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7], a[8], a[9], a[10], a[11], a[12], a[13], a[14], a[15], a[16], a[17], a[18], a[19], a[20], a[21], a[22], a[23], a[24], a[25], a[26], a[27], a[28], a[29], a[30], a[31]};
    wire [31:0] sh_in   = is_left ? a_rev : a;
    wire [31:0] sh_r    = (sh_in >> sh) | ({32{fill}} << (6'd32 - {1'b0, sh}));
    wire [31:0] sh_rev  = {sh_r[0], sh_r[1], sh_r[2], sh_r[3], sh_r[4], sh_r[5], sh_r[6], sh_r[7], sh_r[8], sh_r[9], sh_r[10], sh_r[11], sh_r[12], sh_r[13], sh_r[14], sh_r[15], sh_r[16], sh_r[17], sh_r[18], sh_r[19], sh_r[20], sh_r[21], sh_r[22], sh_r[23], sh_r[24], sh_r[25], sh_r[26], sh_r[27], sh_r[28], sh_r[29], sh_r[30], sh_r[31]};
    wire [31:0] shifted = is_left ? sh_rev : sh_r;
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
            4'd7:    r = shifted;
            4'd8:    r = shifted;
            4'd9:    r = shifted;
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
