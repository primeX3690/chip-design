// AES-256 block encryption and SHA3-256 absorb/finalize. SHA3 bytes in sha_block
// are little-endian by byte index; AES key, plaintext and ciphertext are big-endian.
module aes256_sha3_engine (
    input wire clk, rst, start, mode_sha3,
    input wire [255:0] aes_key,
    input wire [127:0] aes_plaintext,
    input wire sha_init, sha_last,
    input wire [7:0] sha_bytes,
    input wire [1087:0] sha_block,
    output reg busy, done, invalid,
    output reg [127:0] aes_ciphertext,
    output reg [255:0] sha_digest
);
    reg mode, finish_hash, extra_padding;
    reg [4:0] step;
    reg [7:0] rcon;
    reg [127:0] aes_state;
    reg [255:0] key_state;
    reg [1599:0] sponge;
    localparam [1087:0] EMPTY_PAD = {8'h80, 1072'b0, 8'h06};
    wire [1087:0] absorb;
    genvar b;
    generate for (b=0; b<136; b=b+1) begin : block_byte
        wire [7:0] datum = b < sha_bytes ? sha_block[8*b+:8] :
                            sha_last && b == sha_bytes ? 8'h06 : 8'h00;
        assign absorb[8*b+:8] = datum ^ (b == 135 && sha_last && sha_bytes < 136 ? 8'h80 : 8'h00);
    end endgenerate

    wire [255:0] expanded;
    wire [127:0] round_key = step[0] ? key_state[127:0] : expanded[255:128];
    wire [127:0] aes_next;
    wire [1599:0] sha_next;
    wire [255:0] digest;
    aes256_key_pair schedule(key_state, rcon, expanded);
    aes256_round round_aes(aes_state, round_key, step == 14, aes_next);
    sha3_round round_sha(sponge, step, sha_next);
    genvar byte_number;
    generate for (byte_number=0; byte_number<32; byte_number=byte_number+1) begin : bytes
        assign digest[255-8*byte_number-:8] = sha_next[8*byte_number+:8];
    end endgenerate

    always @(posedge clk) begin
        if (rst) begin
            busy<=0; done<=0; invalid<=0; mode<=0; finish_hash<=0; extra_padding<=0;
            step<=0; rcon<=0; aes_state<=0; key_state<=0; sponge<=0; aes_ciphertext<=0; sha_digest<=0;
        end else begin
            done<=0;
            invalid<=0;
            if (start && !busy) begin
                if (mode_sha3 && (sha_bytes > 136 || (!sha_last && sha_bytes != 136))) invalid<=1;
                else begin
                    busy<=1;
                    mode<=mode_sha3;
                    if (mode_sha3) begin
                        sponge<=(sha_init ? 1600'b0 : sponge) ^ {512'b0, absorb};
                        step<=0; finish_hash<=sha_last; extra_padding<=sha_last && sha_bytes == 136;
                    end else begin
                        aes_state<=aes_plaintext ^ aes_key[255:128];
                        key_state<=aes_key; rcon<=8'h01; step<=1;
                    end
                end
            end else if (busy && mode) begin
                sponge<=sha_next;
                step<=step+1'b1;
                if (step == 23) begin
                    if (extra_padding) begin sponge<=sha_next ^ {512'b0, EMPTY_PAD}; step<=0; extra_padding<=0; end
                    else begin
                        if (finish_hash) sha_digest<=digest;
                        done<=1; busy<=0;
                    end
                end
            end else if (busy) begin
                aes_state<=aes_next;
                step<=step+1'b1;
                if (!step[0]) begin
                    key_state<=expanded;
                    rcon<={rcon[6:0],1'b0} ^ (rcon[7] ? 8'h1b : 8'h00);
                end
                if (step == 14) begin aes_ciphertext<=aes_next; done<=1; busy<=0; end
            end
        end
    end
endmodule

module aes256_key_pair(input wire [255:0] key, input wire [7:0] rc, output wire [255:0] next_key);
    wire [31:0] a=key[255:224], b=key[223:192], c=key[191:160], d=key[159:128];
    wire [31:0] e=key[127:96], f=key[95:64], g=key[63:32], h=key[31:0];
    wire [31:0] rot={h[23:0],h[31:24]};
    wire [31:0] t, u;
    wire [31:0] a1=a^t^{rc,24'b0}, b1=b^a1, c1=c^b1, d1=d^c1;
    wire [31:0] e1=e^u, f1=f^e1, g1=g^f1, h1=h^g1;
    genvar i;
    generate for (i=0; i<4; i=i+1) begin : substitute
        aes256_sbox rot_sub(rot[8*i+:8],t[8*i+:8]);
        aes256_sbox sub_word(d1[8*i+:8],u[8*i+:8]);
    end endgenerate
    assign next_key={a1,b1,c1,d1,e1,f1,g1,h1};
endmodule

module aes256_round(input wire [127:0] block, input wire [127:0] key,
                    input wire last, output wire [127:0] next_block);
    wire [127:0] shifted, mixed;
    function automatic [7:0] xtime;
        input [7:0] x;
        begin xtime={x[6:0],1'b0} ^ (x[7] ? 8'h1b : 8'h00); end
    endfunction
    genvar col, row;
    generate for (col=0; col<4; col=col+1) begin : column
        for (row=0; row<4; row=row+1) begin : rows
            aes256_sbox sub_byte(block[127-8*(4*((col+row)%4)+row)-:8], shifted[127-8*(4*col+row)-:8]);
        end
        wire [7:0] a=shifted[127-32*col-:8], b=shifted[119-32*col-:8];
        wire [7:0] c=shifted[111-32*col-:8], d=shifted[103-32*col-:8];
        wire [7:0] all_bytes=a^b^c^d;
        assign mixed[127-32*col-:32]={a^all_bytes^xtime(a^b), b^all_bytes^xtime(b^c),
                                      c^all_bytes^xtime(c^d), d^all_bytes^xtime(d^a)};
    end endgenerate
    assign next_block=(last ? shifted : mixed)^key;
endmodule

module sha3_chi_slice(input wire [4:0] a, output wire [4:0] b);
    assign b[0]=a[0]^(~a[1]&a[2]);
    assign b[1]=a[1]^(~a[2]&a[3]);
    assign b[2]=a[2]^(~a[3]&a[4]);
    assign b[3]=a[3]^(~a[4]&a[0]);
    assign b[4]=a[4]^(~a[0]&a[1]);
endmodule

module sha3_round(input wire [1599:0] a, input wire [4:0] round_number, output wire [1599:0] o);
    wire [63:0] parity [0:4];
    wire [63:0] rotated [0:24];
    wire [1599:0] chi;
    function automatic integer offset;
        input integer i;
        begin case (i)
            0:offset=0; 1:offset=1; 2:offset=62; 3:offset=28; 4:offset=27;
            5:offset=36; 6:offset=44; 7:offset=6; 8:offset=55; 9:offset=20;
            10:offset=3; 11:offset=10; 12:offset=43; 13:offset=25; 14:offset=39;
            15:offset=41; 16:offset=45; 17:offset=15; 18:offset=21; 19:offset=8;
            20:offset=18; 21:offset=2; 22:offset=61; 23:offset=56; default:offset=14;
        endcase end
    endfunction
    function automatic [63:0] constant;
        input [4:0] i;
        begin case (i)
            0:constant=64'h0000000000000001; 1:constant=64'h0000000000008082;
            2:constant=64'h800000000000808a; 3:constant=64'h8000000080008000;
            4:constant=64'h000000000000808b; 5:constant=64'h0000000080000001;
            6:constant=64'h8000000080008081; 7:constant=64'h8000000000008009;
            8:constant=64'h000000000000008a; 9:constant=64'h0000000000000088;
            10:constant=64'h0000000080008009; 11:constant=64'h000000008000000a;
            12:constant=64'h000000008000808b; 13:constant=64'h800000000000008b;
            14:constant=64'h8000000000008089; 15:constant=64'h8000000000008003;
            16:constant=64'h8000000000008002; 17:constant=64'h8000000000000080;
            18:constant=64'h000000000000800a; 19:constant=64'h800000008000000a;
            20:constant=64'h8000000080008081; 21:constant=64'h8000000000008080;
            22:constant=64'h0000000080000001; 23:constant=64'h8000000080008008;
            default:constant=0;
        endcase end
    endfunction
    genvar x, y, bit_number;
    generate for (x=0; x<5; x=x+1) begin : cols
        assign parity[x] = a[64*x+:64] ^ a[64*(x+5)+:64] ^ a[64*(x+10)+:64]
                           ^ a[64*(x+15)+:64] ^ a[64*(x+20)+:64];
        wire [63:0] right = parity[(x+1)%5];
        wire [63:0] theta = parity[(x+4)%5] ^ {right[62:0], right[63]};
        for (y=0; y<5; y=y+1) begin : rows
            localparam integer SHIFT = offset(x+5*y);
            wire [63:0] lane = a[64*(x+5*y)+:64] ^ theta;
            assign rotated[y+5*((2*x+3*y)%5)] = (lane << SHIFT) | (lane >> (64-SHIFT));
        end
    end
    for (y=0; y<5; y=y+1) begin : chi_row
        for (bit_number=0; bit_number<64; bit_number=bit_number+1) begin : chi_bit
            wire [4:0] p, q;
            for (x=0; x<5; x=x+1) begin : chi_lane
                assign p[x]=rotated[x+5*y][bit_number];
                assign chi[64*(x+5*y)+bit_number]=q[x];
            end
            sha3_chi_slice s(p,q);
        end
    end endgenerate
    assign o={chi[1599:64], chi[63:0]^constant(round_number)};
endmodule
