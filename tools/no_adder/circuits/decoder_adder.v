// Negative control 9: the operand reaches the adder through a decoder.
// Only the operand is masked; the sum bits are still a + b.
module decoder_adder (input wire [2:0] sel, input wire [7:0] a,
                      input wire [7:0] b, output wire [7:0] s);
    wire decode = sel == 3'd5;
    wire [7:0] op = {8{decode}} & b;
    wire [7:0] g = a & op, p = a ^ op;
    wire [8:0] c;
    assign c[0] = 1'b0;
    genvar i;
    generate for (i = 0; i < 8; i = i + 1) begin : bits
        assign c[i + 1] = g[i] | (p[i] & c[i]);
        assign s[i] = p[i] ^ c[i];
    end endgenerate
endmodule
